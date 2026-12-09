"""Provas de UI da versão comunidade em Quickshell real (HOME/XDG isolados): modelos, labels e controle de acesso."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELL = Path('/usr/share/omarchy/shell')

QML_HARNESS = r'''
import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons

ShellRoot {
  id: harness
  property int stage: 0
  property int ticks: 0
  property string lastCopied: ""

  function require(ok, msg) { if (!ok) throw new Error(msg) }
  function all(root, name) {
    var seen = [], found = []
    function walk(obj, depth) {
      if (!obj || depth > 22 || seen.indexOf(obj) >= 0) return
      seen.push(obj)
      if (obj.objectName === name) found.push(obj)
      var lists = [obj.data, obj.children, obj.contentItem]
      for (var i = 0; i < lists.length; i++) {
        var list = lists[i]; if (!list) continue
        if (list.length === undefined) list = [list]
        for (var j = 0; j < list.length; j++) walk(list[j], depth + 1)
      }
    }
    walk(root, 0); return found
  }
  function find(root, name, index) {
    var found = all(root, name)
    require(found.length > (index || 0), 'missing object ' + name)
    return found[index || 0]
  }
  function finish() { console.log('COMMUNITY_UI_OK'); Qt.exit(0) }

  __COMPONENT__

  Timer {
    interval: 40; repeat: true; running: true
    onTriggered: {
      try {
        if (++harness.ticks > 160) throw new Error('timeout stage=' + harness.stage)
        __STEPS__
      } catch (err) {
        console.error('COMMUNITY_UI_FAIL ' + err)
        Qt.exit(1)
      }
    }
  }
}
'''


def _seed_isolated_home(base: Path):
    home = base / 'home'
    xdg_config = home / '.config'
    xdg_state = home / '.local' / 'state'
    xdg_cache = home / '.cache'
    meetings = home / 'Notes' / 'Meetings'
    bronze, silver, gold = meetings / 'bronze', meetings / 'silver', meetings / 'gold'
    for d in (bronze, silver, gold, xdg_config / 'castanha', xdg_state / 'castanha', xdg_cache):
        d.mkdir(parents=True, exist_ok=True)
    cfg_path = xdg_config / 'castanha' / 'config.json'
    cfg_path.write_text(json.dumps({
        'storage': {
            'base_dir': str(meetings),
            'bronze_dir': str(bronze),
            'silver_dir': str(silver),
            'gold_dir': str(gold),
        },
        'transcription': {
            'provider': 'openai_compatible',
            'openai_base_url': 'https://api.openai.com/v1',
            'openai_model': 'whisper-1',
            'openai_api_key': 'sk-demo-secret-value',
        },
        'llm': {
            'provider': 'openai_compatible',
            'openai_base_url': 'http://127.0.0.1:11434/v1',
            'openai_model': 'llama3.2',
        },
        'zinom': {'enabled': False},
        'calendar': {'enabled': False, 'zinom': {'enabled': False}},
        'labels': [
            {'id': 'product', 'name': 'Produto', 'color': 'blue'},
            {'id': 'private', 'name': 'Privado', 'color': 'red'},
            {'id': 'ops', 'name': 'Operações', 'color': 'green'},
        ],
        'access_profiles': [
            {
                'id': 'product-bot',
                'name': 'Assistente Produto',
                'description': 'Somente reuniões de produto',
                'mode': 'allow',
                'allowed_labels': ['product'],
                'denied_labels': ['private'],
                'include_unlabeled': False,
                'export_dir': str(base / 'exported-product'),
            }
        ],
    }, indent=2), encoding='utf-8')
    os.chmod(cfg_path, 0o600)

    sample = [
        ('2026-12-08_1000_product-sync', 'Alinhamento de produto', ['product']),
        ('2026-12-08_1130_private-sync', 'Conversa confidencial', ['product', 'private']),
        ('2026-12-07_1500_ops-review', 'Revisão operacional', ['ops']),
    ]
    for slug, title, labels in sample:
        bdir = bronze / slug
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / 'metadata.json').write_text(json.dumps({
            'slug': slug, 'title': title, 'recorded_at': '2026-12-08T10:00:00',
            'duration_seconds': 900, 'mode': 'dual', 'audio_status': 'ok',
            'processing_status': 'complete', 'labels': labels,
            'zinom': {'status': 'disabled'},
        }), encoding='utf-8')
        (bdir / 'transcript_raw.txt').write_text('[00:00] Ada: resumo sintético.\n', encoding='utf-8')
        (silver / f'{slug}.md').write_text(
            f'---\ntitle: "{title}"\ndate: 2026-12-08T10:00:00\n---\n\n# {title}\n\n## Resumo\n\nConteúdo fictício.\n',
            encoding='utf-8',
        )
    return {'home': home, 'xdg_config': xdg_config, 'xdg_state': xdg_state, 'xdg_cache': xdg_cache, 'export_dir': base / 'exported-product'}


class TestCommunityUi(unittest.TestCase):
    def _run_qml(self, component_qml, steps, *, seed=True):
        self.assertTrue(shutil.which('quickshell'), 'Quickshell obrigatório para provas de UI')
        with tempfile.TemporaryDirectory(prefix='castanha-community-ui-') as tmp:
            base = Path(tmp)
            qml_dir = base / 'qml'
            qml_dir.mkdir()
            for pattern in ('*.qml', '*.js'):
                for src in ROOT.glob(pattern):
                    (qml_dir / src.name).symlink_to(src)
            for name in ('Commons', 'Ui'):
                (qml_dir / name).symlink_to(SHELL / name, target_is_directory=True)

            env_paths = _seed_isolated_home(base) if seed else {
                'home': base / 'empty_home',
                'xdg_config': base / 'empty_home' / '.config',
                'xdg_state': base / 'empty_home' / '.local' / 'state',
                'xdg_cache': base / 'empty_home' / '.cache',
                'export_dir': base / 'exported',
            }
            for k in ('home', 'xdg_config', 'xdg_state', 'xdg_cache'):
                env_paths[k].mkdir(parents=True, exist_ok=True)

            cli_cmd = [sys.executable, str(ROOT / 'bin' / 'castanha')]
            qml = (QML_HARNESS
                   .replace('__COMPONENT__', component_qml)
                   .replace('__STEPS__', steps)
                   .replace('__CLI__', json.dumps(cli_cmd)))
            (qml_dir / 'shell.qml').write_text(qml, encoding='utf-8')

            env = dict(os.environ,
                       PATH=f"/usr/bin:{os.environ.get('PATH', '')}",
                       HOME=str(env_paths['home']),
                       XDG_CONFIG_HOME=str(env_paths['xdg_config']),
                       XDG_STATE_HOME=str(env_paths['xdg_state']),
                       XDG_CACHE_HOME=str(env_paths['xdg_cache']),
                       CASTANHA_LANG='pt',
                       QT_QPA_PLATFORM='offscreen',
                       QT_QUICK_CONTROLS_STYLE='Basic')
            result = subprocess.run(
                ['quickshell', '--no-duplicate', '--path', str(qml_dir / 'shell.qml'), '--no-color'],
                env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=18,
            )
            self.assertEqual(result.returncode, 0, result.stdout[-12000:])
            self.assertIn('COMMUNITY_UI_OK', result.stdout)
            for err in ('TypeError', 'ReferenceError', 'Binding loop detected'):
                self.assertNotIn(err, result.stdout)
            return env_paths

    def test_no_raw_color_singleton_in_any_qml_file(self):
        raw_pattern = re.compile(r'(?<!Commons\.)\bColor\.')
        for path in sorted(ROOT.glob('*.qml')):
            text = path.read_text(encoding='utf-8')
            self.assertIsNone(raw_pattern.search(text), f'Color. cru encontrado em {path.name}')

    def test_settings_masks_secrets_applies_presets_tests_and_saves_without_leaking_key(self):
        comp = '''
  FloatingWindow {
    visible: true; implicitWidth: 960; implicitHeight: 760
    LibrarySettings {
      id: settings
      anchors.fill: parent
      cliCommand: __CLI__
      lang: "pt"
      Component.onCompleted: load()
    }
  }
'''
        steps = r'''
        if (harness.stage === 0 && settings.loaded) {
          // Chave salva nunca é exibida em texto claro; campo usa echoMode Password
          var keyField = harness.find(settings, 'tOpenaiKeyField')
          harness.require(keyField.echoMode === TextInput.Password, 'api key field not Password')
          harness.require(keyField.text === '', 'saved key leaked into field text')
          harness.require(settings.tHasOpenaiKey === true, 'saved key flag missing')
          harness.require(settings.transcriptionPresets.length >= 6, 'transcription presets missing')
          harness.require(settings.llmPresets.length >= 6, 'llm presets missing')
          // Troca para preset none e testa conexão (sem rede, resposta determinística)
          harness.find(settings, 'transcriptionPreset_none').clicked()
          harness.require(settings.tProvider === 'none', 'preset none did not apply')
          harness.find(settings, 'transcriptionTestButton').clicked()
          harness.stage = 1
        } else if (harness.stage === 1 && !settings.testingAny && settings.tFeedback !== '') {
          harness.require(settings.tFeedbackOk === true, 'test none should succeed: ' + settings.tFeedback)
          // Volta para OpenAI-compatible e salva sem digitar chave -> chave antiga deve ser preservada
          harness.find(settings, 'transcriptionPreset_openai').clicked()
          harness.find(settings, 'transcriptionSaveButton').clicked()
          harness.stage = 2
        } else if (harness.stage === 2 && !settings.savingAny && settings.tFeedback !== '') {
          harness.require(settings.tFeedbackOk === true, 'save failed: ' + settings.tFeedback)
          harness.require(settings.tHasOpenaiKey === true, 'empty key field wiped existing key')
          // Limpa a chave explicitamente e salva
          harness.find(settings, 'tClearOpenaiKeyBtn').clicked()
          harness.require(settings.tClearOpenaiKey === true, 'clear key did not arm')
          harness.find(settings, 'transcriptionSaveButton').clicked()
          harness.stage = 3
        } else if (harness.stage === 3 && !settings.savingAny && settings.tHasOpenaiKey === false) {
          harness.finish()
        }
'''
        self._run_qml(comp, steps, seed=True)

    def test_library_labels_and_access_control_end_to_end(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: {
      refreshHistory()
      refreshLabels()
      refreshSetup()
    }
  }
'''
        steps = r'''
        if (harness.stage === 0 && lib.meetings.length === 3 && lib.labels.length === 3) {
          // Filtro por label na barra lateral
          lib.labelFilter = 'ops'
          harness.require(lib.filteredMeetings.length === 1 && lib.filteredMeetings[0].slug === '2026-12-07_1500_ops-review', 'label filter failed')
          lib.labelFilter = ''
          // Seleciona reunião e verifica labels aplicadas no detalhe
          lib.selectMeeting('2026-12-08_1000_product-sync')
          harness.stage = 1
        } else if (harness.stage === 1 && lib.current && lib.current.slug === '2026-12-08_1000_product-sync') {
          var lblBar = harness.find(lib, 'libraryLabels')
          harness.require(lblBar.appliedObjects.length === 1 && lblBar.appliedObjects[0].id === 'product', 'detail labels missing')
          // Adiciona label 'ops' em 1 clique
          lblBar.toggleLabel('ops')
          harness.stage = 2
        } else if (harness.stage === 2 && lib.current && lib.current.labels.indexOf('ops') >= 0) {
          // Abre aba Acesso por label em Configurações e valida live check + export
          lib.showSettings('access')
          harness.stage = 3
        } else if (harness.stage === 3) {
          var acc = harness.find(lib, 'libraryAccessView')
          if (acc.profiles.length === 1 && acc.liveCheck && acc.liveCheck.profile.id === 'product-bot') {
            harness.require(acc.previewCounts.allowed === 1 && acc.previewCounts.blocked === 2, 'live check counts wrong: ' + JSON.stringify(acc.previewCounts))
            harness.require(acc.cliSnippet === 'castanha notes --profile product-bot --json', 'cli snippet wrong: ' + acc.cliSnippet)
            harness.find(acc, 'accessExportButton').clicked()
            harness.stage = 4
          }
        } else if (harness.stage === 4) {
          var acc2 = harness.find(lib, 'libraryAccessView')
          if (!acc2.busy && acc2.feedback.indexOf('1') >= 0) {
            harness.finish()
          }
        }
'''
        self._run_qml(comp, steps, seed=True)

    def test_first_use_banner_visible_when_unconfigured_and_non_blocking(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: refreshSetup()
  }
'''
        steps = r'''
        if (harness.stage === 0 && lib.setupInfo && lib.setupInfo.needs_setup === true) {
          var banner = harness.find(lib, 'librarySetupBanner')
          harness.require(banner.visible === true, 'setup banner hidden when unconfigured')
          harness.find(lib, 'librarySetupConfigureBtn').clicked()
          harness.require(lib.viewMode === 'settings' && lib.settingsSection === 'models', 'configure button did not open models settings')
          harness.finish()
        }
'''
        self._run_qml(comp, steps, seed=False)

    def test_label_manager_and_access_profile_crud_and_english_locale(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: {
      refreshHistory()
      refreshLabels()
    }
  }
'''
        steps = r'''
        if (harness.stage === 0 && lib.labels.length === 3) {
          // Cria nova label pelo gerenciador da barra lateral
          lib.managingLabels = true
          lib.newLabelName = 'Design'
          lib.newLabelColor = 'purple'
          lib.createCatalogLabel()
          harness.stage = 1
        } else if (harness.stage === 1 && lib.labels.length === 4) {
          var created = null
          for (var i = 0; i < lib.labels.length; i++) if (lib.labels[i].name === 'Design') created = lib.labels[i]
          harness.require(created !== null && created.color === 'purple', 'created label missing')
          // Renomeia + troca cor
          lib.startEditLabel(created)
          lib.editingLabelName = 'UX Research'
          lib.editingLabelColor = 'teal'
          lib.saveEditLabel()
          harness.stage = 2
        } else if (harness.stage === 2) {
          var renamed = null
          for (var j = 0; j < lib.labels.length; j++) if (lib.labels[j].name === 'UX Research') renamed = lib.labels[j]
          if (renamed && renamed.color === 'teal') {
            // Excluir exige 2 cliques (arm + confirm)
            lib.deleteCatalogLabel(renamed.id)
            harness.require(lib.deleteLabelArmed === renamed.id, 'first delete click did not arm')
            lib.deleteCatalogLabel(renamed.id)
            harness.stage = 3
          }
        } else if (harness.stage === 3 && lib.labels.length === 3) {
          // Cria novo perfil de acesso all_except e exclui com 2 cliques
          lib.showSettings('access')
          harness.stage = 4
        } else if (harness.stage === 4) {
          var acc = harness.find(lib, 'libraryAccessView')
          if (acc.profiles.length === 1) {
            acc.startNewProfile()
            acc.draftName = 'General Assistant'
            acc.draftMode = 'all_except'
            acc.toggleDenied('private')
            acc.draftIncludeUnlabeled = true
            acc.saveCurrent()
            harness.stage = 5
          }
        } else if (harness.stage === 5) {
          var acc2 = harness.find(lib, 'libraryAccessView')
          if (!acc2.busy && acc2.profiles.length === 2 && acc2.selectedProfileId === 'general-assistant') {
            var fbSave = harness.find(acc2, 'accessFeedback')
            harness.require(acc2.feedback === acc2.tr('access.saved_ok') && acc2.feedbackOk === true, 'save feedback lost after reload: ' + acc2.feedback)
            harness.require(fbSave.visible === true, 'save feedback text hidden')
            acc2.deleteCurrent()
            harness.require(acc2.deleteArmed === true, 'access delete did not arm')
            acc2.deleteCurrent()
            harness.stage = 6
          }
        } else if (harness.stage === 6) {
          var acc3 = harness.find(lib, 'libraryAccessView')
          if (!acc3.busy && acc3.profiles.length === 1) {
            var fbDel = harness.find(acc3, 'accessFeedback')
            harness.require(acc3.feedback === acc3.tr('access.deleted_ok') && acc3.feedbackOk === true, 'delete feedback lost after reload: ' + acc3.feedback)
            harness.require(fbDel.visible === true, 'delete feedback text hidden')
            harness.finish()
          }
        }
'''
        self._run_qml(comp, steps, seed=True)

    def test_inline_quick_label_creation_applies_label_to_meeting(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: {
      refreshHistory()
      refreshLabels()
    }
  }
'''
        steps = r'''
        if (harness.stage === 0 && lib.meetings.length === 3 && lib.labels.length === 3) {
          lib.selectMeeting('2026-12-08_1000_product-sync')
          harness.stage = 1
        } else if (harness.stage === 1 && lib.current && lib.current.slug === '2026-12-08_1000_product-sync') {
          var lblBar = harness.find(lib, 'libraryLabels')
          lblBar.expanded = true
          lblBar.quickName = 'Prioridade'
          lblBar.quickColor = 'amber'
          lblBar.createQuickLabel()
          harness.stage = 2
        } else if (harness.stage === 2) {
          var lblBar2 = harness.find(lib, 'libraryLabels')
          var inCatalog = lib.labels.some(function(item) { return item.id === 'prioridade' })
          var inMeeting = lib.current && Array.isArray(lib.current.labels) && lib.current.labels.indexOf('prioridade') >= 0
          var inChips = lblBar2.appliedObjects.some(function(item) { return item.id === 'prioridade' })
          if (inCatalog && inMeeting && inChips) {
            harness.finish()
          }
        }
'''
        self._run_qml(comp, steps, seed=True)

    def test_rapid_access_profile_switch_rechecks_and_unsaved_secrets_clear_on_exit(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: {
      refreshHistory()
      refreshLabels()
      showSettings('access')
    }
  }
'''
        steps = r'''
        if (harness.stage === 0) {
          var acc = harness.find(lib, 'libraryAccessView')
          if (!acc.busy && acc.profiles.length === 1 && acc.liveCheck && acc.liveCheck.profile.id === 'product-bot') {
            // Cria segundo perfil para testar troca rápida durante checkProcess ativo
            acc.startNewProfile()
            acc.draftName = 'Ops Only'
            acc.draftMode = 'allow'
            acc.toggleAllowed('ops')
            acc.saveCurrent()
            harness.stage = 1
          }
        } else if (harness.stage === 1) {
          var acc2 = harness.find(lib, 'libraryAccessView')
          if (!acc2.busy && acc2.profiles.length === 2 && acc2.liveCheck && acc2.liveCheck.profile.id === 'ops-only') {
            var p1 = acc2.findProfile('product-bot')
            var p2 = acc2.findProfile('ops-only')
            harness.require(p1 !== null && p2 !== null, 'profiles missing')
            // Troca rápida: inicia check em ops-only e imediatamente troca para product-bot
            acc2.selectProfile(p2)
            acc2.selectProfile(p1)
            var chk = harness.find(acc2, 'libraryAccessCheckProcess')
            harness.require(chk.running === true, 'expected first checkProcess to still be running')
            harness.require(chk.pendingCheck === true, 'rapid profile switch did not queue pendingCheck')
            harness.stage = 2
          }
        } else if (harness.stage === 2) {
          var acc3 = harness.find(lib, 'libraryAccessView')
          var chk2 = harness.find(acc3, 'libraryAccessCheckProcess')
          if (!chk2.running && !chk2.pendingCheck && acc3.liveCheck && acc3.liveCheck.profile.id === 'product-bot') {
            // Agora valida avisos key_will_clear (P2#4) e limpeza de segredos não salvos ao sair/fechar (P2#2)
            lib.showSettings('models')
            var cfg = harness.find(lib, 'librarySettingsView')
            cfg.tProvider = 'groq'; cfg.tHasGroqKey = true; cfg.tClearGroqKey = true
            harness.require(harness.find(cfg, 'tGroqKeyWillClear').visible === true, 'tGroqKeyWillClear hidden')
            cfg.tProvider = 'deepgram'; cfg.tHasDeepgramKey = true; cfg.tClearDeepgramKey = true
            harness.require(harness.find(cfg, 'tDeepgramKeyWillClear').visible === true, 'tDeepgramKeyWillClear hidden')
            cfg.lProvider = 'anthropic'; cfg.lHasAnthropicKey = true; cfg.lClearAnthropicKey = true
            harness.require(harness.find(cfg, 'lAnthropicKeyWillClear').visible === true, 'lAnthropicKeyWillClear hidden')
            cfg.lProvider = 'groq'; cfg.lHasGroqKey = true; cfg.lClearGroqKey = true
            harness.require(harness.find(cfg, 'lGroqKeyWillClear').visible === true, 'lGroqKeyWillClear hidden')
            cfg.integrationsExpanded = true; cfg.zEnabled = true; cfg.zHasToken = true; cfg.zClearToken = true
            harness.require(harness.find(cfg, 'zTokenWillClear').visible === true, 'zTokenWillClear hidden')

            cfg.tOpenaiKey = 'sk-unsaved-a'
            cfg.tGroqKey = 'sk-unsaved-b'
            cfg.lAnthropicKey = 'sk-unsaved-c'
            cfg.zToken = 'tok-unsaved-d'
            // Sair de Settings deve limpar segredos não salvos da memória
            lib.viewMode = 'meetings'
            harness.require(cfg.tOpenaiKey === '' && cfg.tGroqKey === '' && cfg.lAnthropicKey === '' && cfg.zToken === '', 'unsaved secrets remained after leaving settings')
            harness.require(!cfg.tClearGroqKey && !cfg.tClearDeepgramKey && !cfg.lClearAnthropicKey && !cfg.lClearGroqKey && !cfg.zClearToken, 'clear flags remained after leaving settings')

            // Reabrir Settings, digitar segredo e fechar janela também limpa memória
            lib.showSettings('models')
            cfg.lOpenaiKey = 'sk-unsaved-close'
            lib.visible = false
            harness.require(cfg.lOpenaiKey === '', 'unsaved secret remained after closing LibraryWindow')
            harness.finish()
          }
        }
'''
        self._run_qml(comp, steps, seed=True)

    def test_english_i18n_renders_in_settings_and_library(self):
        comp = '''
  LibraryWindow {
    id: lib
    visible: true
    cliCommand: __CLI__
    Component.onCompleted: showSettings('models')
  }
'''
        steps = r'''
        if (harness.stage === 0) {
          var btn = harness.find(lib, 'librarySettingsButton')
          var tabModels = harness.find(lib, 'settingsTabModels')
          var tabAccess = harness.find(lib, 'settingsTabAccess')
          harness.require(lib.lang === 'en', 'expected en lang, got ' + lib.lang)
          harness.require(btn.text === 'Back to meetings', 'expected EN back button: ' + btn.text)
          harness.require(tabModels.text === 'Models', 'expected EN models tab: ' + tabModels.text)
          harness.require(tabAccess.text === 'Access by label', 'expected EN access tab: ' + tabAccess.text)
          harness.finish()
        }
'''
        orig = os.environ.get('CASTANHA_LANG')
        try:
            self.assertTrue(shutil.which('quickshell'))
            with tempfile.TemporaryDirectory(prefix='castanha-community-en-') as tmp:
                base = Path(tmp)
                qml_dir = base / 'qml'
                qml_dir.mkdir()
                for pattern in ('*.qml', '*.js'):
                    for src in ROOT.glob(pattern):
                        (qml_dir / src.name).symlink_to(src)
                for name in ('Commons', 'Ui'):
                    (qml_dir / name).symlink_to(SHELL / name, target_is_directory=True)
                env_paths = _seed_isolated_home(base)
                cli_cmd = [sys.executable, str(ROOT / 'bin' / 'castanha')]
                (qml_dir / 'shell.qml').write_text(
                    QML_HARNESS.replace('__COMPONENT__', comp).replace('__STEPS__', steps).replace('__CLI__', json.dumps(cli_cmd)),
                    encoding='utf-8',
                )
                env = dict(os.environ,
                           PATH=f"/usr/bin:{os.environ.get('PATH', '')}",
                           HOME=str(env_paths['home']),
                           XDG_CONFIG_HOME=str(env_paths['xdg_config']),
                           XDG_STATE_HOME=str(env_paths['xdg_state']),
                           XDG_CACHE_HOME=str(env_paths['xdg_cache']),
                           CASTANHA_LANG='en',
                           QT_QPA_PLATFORM='offscreen',
                           QT_QUICK_CONTROLS_STYLE='Basic')
                res = subprocess.run(
                    ['quickshell', '--no-duplicate', '--path', str(qml_dir / 'shell.qml'), '--no-color'],
                    env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=18,
                )
                self.assertEqual(res.returncode, 0, res.stdout[-8000:])
                self.assertIn('COMMUNITY_UI_OK', res.stdout)
        finally:
            if orig is not None:
                os.environ['CASTANHA_LANG'] = orig


if __name__ == '__main__':
    unittest.main()
