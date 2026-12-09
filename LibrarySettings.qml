// Configurações da versão comunidade: modelos plugáveis (Transcrição + LLM), integrações opcionais e controle de acesso por label.
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui as OmarchyUi
import "LibraryLogic.js" as LibraryLogic
import "i18n.js" as I18N

ColumnLayout {
  id: root
  property var cliCommand: ["castanha"]
  property var labels: []
  property var meetings: []
  property string lang: "pt"
  property string activeSection: "models" // "models" | "access"
  property color foreground: Commons.Color.popups.text
  property color background: Commons.Color.popups.background
  property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family

  readonly property bool dark: LibraryLogic.isDarkColor(background)
  readonly property color muted: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.66)
  readonly property color okColor: LibraryLogic.labelColor("green", accent, foreground, Commons.Color.warning, Commons.Color.urgent, dark)
  readonly property color dangerColor: dark && Commons.Color.urgent.hslLightness < 0.55 ? Qt.lighter(Commons.Color.urgent, 1.35) : Commons.Color.urgent

  property var setupInfo: ({transcription_ready: false, llm_ready: false, needs_setup: true, config_exists: false})
  property var transcriptionPresets: []
  property var llmPresets: []
  property bool loaded: false
  property string loadError: ""
  property bool integrationsExpanded: false

  // Rascunho de transcrição
  property string tProvider: "none"
  property string tLanguage: "auto"
  property string tOpenaiBaseUrl: "https://api.openai.com/v1"
  property string tOpenaiModel: "whisper-1"
  property string tOpenaiKey: ""
  property bool tHasOpenaiKey: false
  property bool tClearOpenaiKey: false
  property string tGroqModel: "whisper-large-v3-turbo"
  property string tGroqKey: ""
  property bool tHasGroqKey: false
  property bool tClearGroqKey: false
  property string tDeepgramModel: "nova-2"
  property string tDeepgramKey: ""
  property bool tHasDeepgramKey: false
  property bool tClearDeepgramKey: false
  property string tLocalBackend: "whisper_cpp"
  property string tLocalModel: "small"
  property string tLocalCommand: ""
  property string tLocalBaseUrl: "http://127.0.0.1:8080/v1"
  property string tVpsSshHost: ""
  property string tVpsEndpoint: ""
  property string tVpsToken: ""
  property bool tHasVpsToken: false
  property bool tClearVpsToken: false
  property bool tShowVpsOption: false

  property string tFeedback: ""
  property bool tFeedbackOk: true

  // Rascunho de LLM
  property string lProvider: "none"
  property string lOpenaiBaseUrl: "https://api.openai.com/v1"
  property string lOpenaiModel: "gpt-4o-mini"
  property string lOpenaiKey: ""
  property bool lHasOpenaiKey: false
  property bool lClearOpenaiKey: false
  property string lAnthropicBaseUrl: "https://api.anthropic.com"
  property string lAnthropicModel: "claude-sonnet-4-20250514"
  property string lAnthropicKey: ""
  property bool lHasAnthropicKey: false
  property bool lClearAnthropicKey: false
  property string lGroqModel: "openai/gpt-oss-120b"
  property string lGroqKey: ""
  property bool lHasGroqKey: false
  property bool lClearGroqKey: false
  property string lOpenclawHost: ""
  property string lHermesHost: ""
  property bool lShowSshOption: false

  property string lFeedback: ""
  property bool lFeedbackOk: true

  // Rascunho de Integrações (Zinom opcional)
  property bool zEnabled: false
  property string zEndpoint: ""
  property string zToken: ""
  property bool zHasToken: false
  property bool zClearToken: false
  property bool zCalendarEnabled: true
  property string zFeedback: ""
  property bool zFeedbackOk: true

  readonly property bool savingAny: saveProcess.running
  readonly property bool testingAny: testProcess.running

  signal settingsSaved(var setup)
  signal copyRequested(string text)
  signal accessProfilesChanged()

  spacing: Style.space(12)

  function tr(key) { return I18N.t(key, lang) }

  function clearUnsavedSecrets() {
    tOpenaiKey = ""; tClearOpenaiKey = false
    tGroqKey = ""; tClearGroqKey = false
    tDeepgramKey = ""; tClearDeepgramKey = false
    tVpsToken = ""; tClearVpsToken = false
    lOpenaiKey = ""; lClearOpenaiKey = false
    lAnthropicKey = ""; lClearAnthropicKey = false
    lGroqKey = ""; lClearGroqKey = false
    zToken = ""; zClearToken = false
    if (!saveProcess.running) saveProcess.pendingStdin = ""
    if (!testProcess.running) testProcess.pendingStdin = ""
  }

  function load() {
    if (!getProcess.running) {
      loadError = ""
      getProcess.command = cliCommand.concat(["settings", "get", "--json"])
      getProcess.running = true
    }
    if (accessView) accessView.loadProfiles()
  }

  function applySettingsPayload(res) {
    if (!res) return
    var t = res.transcription || {}
    var l = res.llm || {}
    var z = (res.integrations && res.integrations.zinom) ? res.integrations.zinom : {}
    var presets = res.presets || {}

    transcriptionPresets = Array.isArray(presets.transcription) ? presets.transcription : []
    llmPresets = Array.isArray(presets.llm) ? presets.llm : []
    if (res.setup) setupInfo = res.setup

    tProvider = String(t.provider || "none")
    tLanguage = String(t.language || "auto")
    tOpenaiBaseUrl = String(t.openai_base_url || "https://api.openai.com/v1")
    tOpenaiModel = String(t.openai_model || "whisper-1")
    tOpenaiKey = ""; tHasOpenaiKey = Boolean(t.has_openai_api_key); tClearOpenaiKey = false
    tGroqModel = String(t.groq_model || "whisper-large-v3-turbo")
    tGroqKey = ""; tHasGroqKey = Boolean(t.has_groq_api_key); tClearGroqKey = false
    tDeepgramModel = String(t.deepgram_model || "nova-2")
    tDeepgramKey = ""; tHasDeepgramKey = Boolean(t.has_deepgram_api_key); tClearDeepgramKey = false
    tLocalBackend = String(t.local_backend || "whisper_cpp")
    tLocalModel = String(t.local_model || "small")
    tLocalCommand = String(t.local_command || "")
    tLocalBaseUrl = String(t.local_base_url || "http://127.0.0.1:8080/v1")
    tVpsSshHost = String(t.vps_ssh_host || "")
    tVpsEndpoint = String(t.vps_endpoint || "")
    tVpsToken = ""; tHasVpsToken = Boolean(t.has_vps_auth_token); tClearVpsToken = false
    tShowVpsOption = (tProvider === "vps_ssh" || tProvider === "vps" || tVpsSshHost !== "")

    lProvider = String(l.provider || "none")
    lOpenaiBaseUrl = String(l.openai_base_url || "https://api.openai.com/v1")
    lOpenaiModel = String(l.openai_model || "gpt-4o-mini")
    lOpenaiKey = ""; lHasOpenaiKey = Boolean(l.has_openai_api_key); lClearOpenaiKey = false
    lAnthropicBaseUrl = String(l.anthropic_base_url || "https://api.anthropic.com")
    lAnthropicModel = String(l.anthropic_model || "claude-sonnet-4-20250514")
    lAnthropicKey = ""; lHasAnthropicKey = Boolean(l.has_anthropic_api_key); lClearAnthropicKey = false
    lGroqModel = String(l.model || "openai/gpt-oss-120b")
    lGroqKey = ""; lHasGroqKey = Boolean(l.has_api_key); lClearGroqKey = false
    lOpenclawHost = String(l.openclaw_ssh_host || "")
    lHermesHost = String(l.hermes_ssh_host || "")
    lShowSshOption = (lProvider === "openclaw_ssh" || lProvider === "hermes_ssh" || lOpenclawHost !== "" || lHermesHost !== "")

    zEnabled = Boolean(z.enabled)
    zEndpoint = String(z.endpoint || "")
    zToken = ""; zHasToken = Boolean(z.has_token); zClearToken = false
    zCalendarEnabled = z.calendar_zinom_enabled !== false
    if (zEnabled) integrationsExpanded = true
    loaded = true
  }

  function applyTranscriptionPreset(preset) {
    if (!preset) return
    tProvider = String(preset.provider || "none")
    var f = preset.fields || {}
    if (f.openai_base_url !== undefined) tOpenaiBaseUrl = String(f.openai_base_url)
    if (f.openai_model !== undefined) tOpenaiModel = String(f.openai_model)
    if (f.groq_model !== undefined) tGroqModel = String(f.groq_model)
    if (f.deepgram_model !== undefined) tDeepgramModel = String(f.deepgram_model)
    if (f.local_backend !== undefined) tLocalBackend = String(f.local_backend)
    if (f.local_model !== undefined) tLocalModel = String(f.local_model)
    if (f.local_command !== undefined) tLocalCommand = String(f.local_command)
    if (f.local_base_url !== undefined) tLocalBaseUrl = String(f.local_base_url)
    tFeedback = ""
  }

  function applyLlmPreset(preset) {
    if (!preset) return
    lProvider = String(preset.provider || "none")
    var f = preset.fields || {}
    if (f.openai_base_url !== undefined) lOpenaiBaseUrl = String(f.openai_base_url)
    if (f.openai_model !== undefined) lOpenaiModel = String(f.openai_model)
    if (f.anthropic_base_url !== undefined) lAnthropicBaseUrl = String(f.anthropic_base_url)
    if (f.anthropic_model !== undefined) lAnthropicModel = String(f.anthropic_model)
    if (f.model !== undefined) lGroqModel = String(f.model)
    lFeedback = ""
  }

  function isTranscriptionPresetActive(preset) {
    if (!preset || preset.provider !== tProvider) return false
    var f = preset.fields || {}
    if (preset.provider === "local_whisper") return f.local_backend === tLocalBackend
    if (preset.provider === "openai_compatible" && f.openai_base_url) return tOpenaiBaseUrl.indexOf(f.openai_base_url) === 0
    return true
  }

  function isLlmPresetActive(preset) {
    if (!preset || preset.provider !== lProvider) return false
    var f = preset.fields || {}
    if (preset.provider === "openai_compatible" && f.openai_base_url) return lOpenaiBaseUrl.indexOf(f.openai_base_url) === 0
    return true
  }

  function currentTranscriptionDraft() {
    return LibraryLogic.buildTranscriptionPayload({
      provider: tProvider,
      language: tLanguage,
      openai_base_url: tOpenaiBaseUrl,
      openai_model: tOpenaiModel,
      openai_api_key: tOpenaiKey,
      clear_openai_api_key: tClearOpenaiKey,
      groq_model: tGroqModel,
      groq_api_key: tGroqKey,
      clear_groq_api_key: tClearGroqKey,
      deepgram_model: tDeepgramModel,
      deepgram_api_key: tDeepgramKey,
      clear_deepgram_api_key: tClearDeepgramKey,
      local_backend: tLocalBackend,
      local_model: tLocalModel,
      local_command: tLocalCommand,
      local_base_url: tLocalBaseUrl,
      vps_ssh_host: tVpsSshHost,
      vps_endpoint: tVpsEndpoint,
      vps_auth_token: tVpsToken,
      clear_vps_auth_token: tClearVpsToken
    })
  }

  function currentLlmDraft() {
    return LibraryLogic.buildLlmPayload({
      provider: lProvider,
      openai_base_url: lOpenaiBaseUrl,
      openai_model: lOpenaiModel,
      openai_api_key: lOpenaiKey,
      clear_openai_api_key: lClearOpenaiKey,
      anthropic_base_url: lAnthropicBaseUrl,
      anthropic_model: lAnthropicModel,
      anthropic_api_key: lAnthropicKey,
      clear_anthropic_api_key: lClearAnthropicKey,
      model: lGroqModel,
      api_key: lGroqKey,
      clear_api_key: lClearGroqKey,
      openclaw_ssh_host: lOpenclawHost,
      hermes_ssh_host: lHermesHost
    })
  }

  function saveSection(section) {
    if (saveProcess.running) return
    var payload = {}
    if (section === "transcription") {
      payload.transcription = currentTranscriptionDraft()
      tFeedback = ""
    } else if (section === "llm") {
      payload.llm = currentLlmDraft()
      lFeedback = ""
    } else if (section === "zinom") {
      payload.integrations = {
        zinom: LibraryLogic.buildZinomPayload({
          enabled: zEnabled,
          endpoint: zEndpoint,
          token: zToken,
          clear_token: zClearToken,
          calendar_zinom_enabled: zCalendarEnabled
        })
      }
      zFeedback = ""
    } else return
    saveProcess.targetSection = section
    saveProcess.pendingStdin = JSON.stringify(payload)
    saveProcess.stdinEnabled = true
    saveProcess.command = cliCommand.concat(["settings", "save", "--stdin", "--json"])
    saveProcess.running = true
  }

  function testSection(target) {
    if (testProcess.running) return
    var payload = { target: target }
    if (target === "transcription") {
      payload.transcription = currentTranscriptionDraft()
      tFeedback = ""
    } else {
      payload.llm = currentLlmDraft()
      lFeedback = ""
    }
    testProcess.targetSection = target
    testProcess.pendingStdin = JSON.stringify(payload)
    testProcess.stdinEnabled = true
    testProcess.command = cliCommand.concat(["settings", "test", "--stdin", "--json"])
    testProcess.running = true
  }

  Process {
    id: getProcess
    objectName: "librarySettingsGetProcess"
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok") throw new Error(res.message || root.tr("settings.load_error"))
        root.applySettingsPayload(res)
        root.loadError = ""
      } catch (e) {
        root.loadError = String(e.message || "") || root.tr("settings.load_error")
      }
    }
  }

  Process {
    id: saveProcess
    objectName: "librarySettingsSaveProcess"
    property string targetSection: ""
    property string pendingStdin: ""
    stdinEnabled: true
    stdout: StdioCollector {}
    onStarted: { write(pendingStdin); pendingStdin = ""; stdinEnabled = false }
    onRunningChanged: if (!running) pendingStdin = ""
    onExited: function(code) {
      pendingStdin = ""
      var section = targetSection
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok") throw new Error(res.message || root.tr("settings.save_error"))
        root.applySettingsPayload(res)
        if (section === "transcription") { root.tFeedbackOk = true; root.tFeedback = root.tr("settings.saved_ok") }
        else if (section === "llm") { root.lFeedbackOk = true; root.lFeedback = root.tr("settings.saved_ok") }
        else if (section === "zinom") { root.zFeedbackOk = true; root.zFeedback = root.tr("settings.saved_ok") }
        root.settingsSaved(res.setup || root.setupInfo)
      } catch (e) {
        var msg = String(e.message || "") || root.tr("settings.save_error")
        if (section === "transcription") { root.tFeedbackOk = false; root.tFeedback = msg }
        else if (section === "llm") { root.lFeedbackOk = false; root.lFeedback = msg }
        else if (section === "zinom") { root.zFeedbackOk = false; root.zFeedback = msg }
      }
    }
  }

  Process {
    id: testProcess
    objectName: "librarySettingsTestProcess"
    property string targetSection: ""
    property string pendingStdin: ""
    stdinEnabled: true
    stdout: StdioCollector {}
    onStarted: { write(pendingStdin); pendingStdin = ""; stdinEnabled = false }
    onRunningChanged: if (!running) pendingStdin = ""
    onExited: function(code) {
      pendingStdin = ""
      var section = targetSection
      var ok = false
      var msg = root.tr("settings.test_error")
      try {
        var res = JSON.parse(stdout.text)
        ok = (code === 0 && res.status === "ok" && res.ok === true)
        msg = res.message || (ok ? root.tr("settings.status_ready") : root.tr("settings.test_error"))
      } catch (e) {
        ok = false
        msg = root.tr("settings.test_error")
      }
      if (section === "transcription") { root.tFeedbackOk = ok; root.tFeedback = msg }
      else if (section === "llm") { root.lFeedbackOk = ok; root.lFeedback = msg }
    }
  }

  // Sub-abas: Modelos | Acesso por label
  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(8)
    OmarchyUi.BorderSurface {
      implicitWidth: subTabRow.implicitWidth + Style.space(8)
      implicitHeight: subTabRow.implicitHeight + Style.space(6)
      radius: Style.cornerRadius
      color: Style.normalFillFor(root.foreground, root.accent)
      borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.14), Style.normalBorderWidth)
      Row {
        id: subTabRow
        anchors.centerIn: parent
        spacing: Style.space(4)
        LibraryButton {
          objectName: "settingsTabModels"
          subtle: true
          implicitHeight: Style.space(28)
          selected: root.activeSection === "models"
          iconText: "󰒓"
          text: root.tr("settings.tab_models")
          foreground: root.foreground
          accent: root.accent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          onClicked: root.activeSection = "models"
        }
        LibraryButton {
          objectName: "settingsTabAccess"
          subtle: true
          implicitHeight: Style.space(28)
          selected: root.activeSection === "access"
          iconText: "󰒃"
          text: root.tr("settings.tab_access")
          foreground: root.foreground
          accent: root.accent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          onClicked: {
            root.activeSection = "access"
            accessView.loadProfiles()
          }
        }
      }
    }
    Item { Layout.fillWidth: true }
    Text {
      visible: root.loadError !== ""
      text: root.loadError
      textFormat: Text.PlainText
      color: root.dangerColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }
  }

  OmarchyUi.PanelSeparator { Layout.fillWidth: true; foreground: root.foreground }

  ScrollView {
    id: settingsScroll
    Layout.fillWidth: true
    Layout.fillHeight: true
    clip: true
    contentWidth: availableWidth

    ColumnLayout {
      width: Math.min(settingsScroll.availableWidth - Style.space(4), Style.space(760))
      spacing: Style.space(14)

      // ======================== ABA 1: MODELOS ========================
      ColumnLayout {
        visible: root.activeSection === "models"
        Layout.fillWidth: true
        spacing: Style.space(14)

        // ---------- CARD 1: TRANSCRIÇÃO ----------
        OmarchyUi.BorderSurface {
          objectName: "settingsTranscriptionCard"
          Layout.fillWidth: true
          implicitHeight: transCol.implicitHeight + Style.space(24)
          radius: Style.cornerRadius
          color: Style.normalFillFor(root.foreground, root.accent)
          borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

          ColumnLayout {
            id: transCol
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: Style.space(12)
            spacing: Style.space(10)

            RowLayout {
              Layout.fillWidth: true
              spacing: Style.space(8)
              Text {
                text: root.tr("settings.transcription")
                textFormat: Text.PlainText
                color: root.muted
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 0.9
              }
              Item { Layout.fillWidth: true }
              OmarchyUi.BorderSurface {
                implicitWidth: tBadgeTxt.implicitWidth + Style.space(12)
                implicitHeight: Style.space(20)
                radius: Style.cornerRadius
                readonly property color badgeTone: root.setupInfo.transcription_ready ? root.okColor : root.muted
                color: Qt.rgba(badgeTone.r, badgeTone.g, badgeTone.b, root.dark ? 0.22 : 0.12)
                borderSpec: Border.flat(Qt.rgba(badgeTone.r, badgeTone.g, badgeTone.b, 0.45), Style.normalBorderWidth)
                Text {
                  id: tBadgeTxt
                  anchors.centerIn: parent
                  text: root.setupInfo.transcription_ready ? root.tr("settings.status_ready") : (root.tProvider === "none" ? root.tr("settings.status_disabled") : root.tr("settings.status_pending"))
                  textFormat: Text.PlainText
                  color: parent.badgeTone
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.weight: Font.DemiBold
                }
              }
            }

            // Presets rápidos de Transcrição
            Flow {
              Layout.fillWidth: true
              spacing: Style.space(6)
              Repeater {
                model: root.transcriptionPresets
                LibraryButton {
                  required property var modelData
                  objectName: "transcriptionPreset_" + modelData.id
                  subtle: false
                  selected: root.isTranscriptionPresetActive(modelData)
                  text: modelData.name
                  foreground: root.foreground
                  accent: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  implicitHeight: Style.space(26)
                  onClicked: root.applyTranscriptionPreset(modelData)
                }
              }
              LibraryButton {
                visible: root.tShowVpsOption
                subtle: false
                selected: root.tProvider === "vps_ssh"
                text: "VPS SSH"
                foreground: root.foreground
                accent: root.accent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                implicitHeight: Style.space(26)
                onClicked: root.tProvider = "vps_ssh"
              }
            }

            // Campos dinâmicos por provedor de Transcrição
            ColumnLayout {
              visible: root.tProvider === "openai_compatible"
              Layout.fillWidth: true
              spacing: Style.space(8)
              GridLayout {
                Layout.fillWidth: true
                columns: 2
                columnSpacing: Style.space(10)
                rowSpacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.base_url"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: tOpenaiUrlField; objectName: "tOpenaiUrlField"; Layout.fillWidth: true; text: root.tOpenaiBaseUrl
                    color: root.foreground; placeholderTextColor: root.muted; selectionColor: Style.selectionFillFor(root.foreground, root.accent)
                    font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.tOpenaiBaseUrl = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tOpenaiUrlField.activeFocus, tOpenaiUrlField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tOpenaiUrlField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: tOpenaiModelField; objectName: "tOpenaiModelField"; Layout.fillWidth: true; text: root.tOpenaiModel
                    color: root.foreground; placeholderTextColor: root.muted; selectionColor: Style.selectionFillFor(root.foreground, root.accent)
                    font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.tOpenaiModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tOpenaiModelField.activeFocus, tOpenaiModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tOpenaiModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
              }
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.tHasOpenaiKey && !root.tClearOpenaiKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { visible: root.tClearOpenaiKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: tOpenaiKeyField; objectName: "tOpenaiKeyField"; Layout.fillWidth: true; text: root.tOpenaiKey
                    echoMode: TextInput.Password
                    placeholderText: root.tHasOpenaiKey && !root.tClearOpenaiKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; selectionColor: Style.selectionFillFor(root.foreground, root.accent)
                    font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.tOpenaiKey = text; if (text.trim() !== "") root.tClearOpenaiKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tOpenaiKeyField.activeFocus, tOpenaiKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tOpenaiKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  objectName: "tClearOpenaiKeyBtn"
                  visible: root.tHasOpenaiKey && !root.tClearOpenaiKey
                  Layout.alignment: Qt.AlignBottom
                  subtle: true
                  text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor
                  font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.tOpenaiKey = ""; root.tClearOpenaiKey = true }
                }
              }
            }

            ColumnLayout {
              visible: root.tProvider === "groq"
              Layout.fillWidth: true; spacing: Style.space(8)
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.preferredWidth: Style.space(220); spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: tGroqModelField; Layout.fillWidth: true; text: root.tGroqModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.tGroqModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tGroqModelField.activeFocus, tGroqModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tGroqModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.tHasGroqKey && !root.tClearGroqKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { objectName: "tGroqKeyWillClear"; visible: root.tClearGroqKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: tGroqKeyField; Layout.fillWidth: true; text: root.tGroqKey; echoMode: TextInput.Password
                    placeholderText: root.tHasGroqKey && !root.tClearGroqKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.tGroqKey = text; if (text.trim() !== "") root.tClearGroqKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tGroqKeyField.activeFocus, tGroqKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tGroqKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  visible: root.tHasGroqKey && !root.tClearGroqKey
                  Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.tGroqKey = ""; root.tClearGroqKey = true }
                }
              }
            }

            ColumnLayout {
              visible: root.tProvider === "deepgram"
              Layout.fillWidth: true; spacing: Style.space(8)
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.preferredWidth: Style.space(220); spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: tDeepgramModelField; Layout.fillWidth: true; text: root.tDeepgramModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.tDeepgramModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tDeepgramModelField.activeFocus, tDeepgramModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tDeepgramModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.tHasDeepgramKey && !root.tClearDeepgramKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { objectName: "tDeepgramKeyWillClear"; visible: root.tClearDeepgramKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: tDeepgramKeyField; Layout.fillWidth: true; text: root.tDeepgramKey; echoMode: TextInput.Password
                    placeholderText: root.tHasDeepgramKey && !root.tClearDeepgramKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.tDeepgramKey = text; if (text.trim() !== "") root.tClearDeepgramKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tDeepgramKeyField.activeFocus, tDeepgramKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tDeepgramKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  visible: root.tHasDeepgramKey && !root.tClearDeepgramKey
                  Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.tDeepgramKey = ""; root.tClearDeepgramKey = true }
                }
              }
            }

            ColumnLayout {
              visible: root.tProvider === "local_whisper"
              Layout.fillWidth: true; spacing: Style.space(8)
              GridLayout {
                Layout.fillWidth: true; columns: 2; columnSpacing: Style.space(10); rowSpacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.local_backend"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  OmarchyUi.Dropdown {
                    Layout.fillWidth: true; showLabel: false
                    options: [{value: "whisper_cpp", label: "whisper.cpp (CLI)"}, {value: "faster_whisper", label: "faster-whisper (Python)"}, {value: "http", label: "HTTP local (/v1)"}]
                    value: root.tLocalBackend
                    foreground: root.foreground; background: root.background; accent: root.accent; fontFamily: root.fontFamily
                    onChanged: function(v) { root.tLocalBackend = String(v) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: tLocalModelField; Layout.fillWidth: true; text: root.tLocalModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.tLocalModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(tLocalModelField.activeFocus, tLocalModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tLocalModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
              }
              ColumnLayout {
                visible: root.tLocalBackend === "http"
                Layout.fillWidth: true; spacing: Style.space(3)
                Text { text: root.tr("settings.base_url"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                TextField {
                  id: tLocalUrlField; Layout.fillWidth: true; text: root.tLocalBaseUrl
                  color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                  onTextEdited: root.tLocalBaseUrl = text
                  background: OmarchyUi.BorderSurface { color: Style.controlFill(tLocalUrlField.activeFocus, tLocalUrlField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tLocalUrlField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                }
              }
              ColumnLayout {
                visible: root.tLocalBackend === "whisper_cpp"
                Layout.fillWidth: true; spacing: Style.space(3)
                Text { text: root.tr("settings.local_command"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                TextField {
                  id: tLocalCmdField; Layout.fillWidth: true; text: root.tLocalCommand
                  placeholderText: "whisper-cli"
                  color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                  onTextEdited: root.tLocalCommand = text
                  background: OmarchyUi.BorderSurface { color: Style.controlFill(tLocalCmdField.activeFocus, tLocalCmdField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tLocalCmdField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                }
              }
            }

            ColumnLayout {
              visible: root.tProvider === "vps_ssh"
              Layout.fillWidth: true; spacing: Style.space(3)
              Text { text: root.tr("settings.ssh_host"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
              TextField {
                id: tVpsHostField; Layout.fillWidth: true; text: root.tVpsSshHost
                color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                onTextEdited: root.tVpsSshHost = text
                background: OmarchyUi.BorderSurface { color: Style.controlFill(tVpsHostField.activeFocus, tVpsHostField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(tVpsHostField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
              }
            }

            Text {
              visible: root.tProvider === "none"
              Layout.fillWidth: true
              text: root.tr("settings.none_transcription_hint")
              textFormat: Text.PlainText; wrapMode: Text.Wrap
              color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
            }

            // Ações de Transcrição
            RowLayout {
              Layout.fillWidth: true
              spacing: Style.space(8)
              LibraryButton {
                objectName: "transcriptionTestButton"
                iconText: "󰤨"
                text: testProcess.running && testProcess.targetSection === "transcription" ? root.tr("btn.testing") : root.tr("btn.test_connection")
                enabled: !root.testingAny && !root.savingAny
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                onClicked: root.testSection("transcription")
              }
              LibraryButton {
                objectName: "transcriptionSaveButton"
                accentEmphasis: true
                iconText: "󰆓"
                text: saveProcess.running && saveProcess.targetSection === "transcription" ? root.tr("btn.saving") : root.tr("btn.save")
                enabled: !root.savingAny && !root.testingAny
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                onClicked: root.saveSection("transcription")
              }
              Text {
                objectName: "transcriptionFeedback"
                Layout.fillWidth: true
                visible: root.tFeedback !== ""
                text: root.tFeedback
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                color: root.tFeedbackOk ? root.okColor : root.dangerColor
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
              }
            }
          }
        }

        // ---------- CARD 2: RESUMO E FATOS (LLM) ----------
        OmarchyUi.BorderSurface {
          objectName: "settingsLlmCard"
          Layout.fillWidth: true
          implicitHeight: llmCol.implicitHeight + Style.space(24)
          radius: Style.cornerRadius
          color: Style.normalFillFor(root.foreground, root.accent)
          borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

          ColumnLayout {
            id: llmCol
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: Style.space(12)
            spacing: Style.space(10)

            RowLayout {
              Layout.fillWidth: true
              spacing: Style.space(8)
              Text {
                text: root.tr("settings.llm")
                textFormat: Text.PlainText
                color: root.muted
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 0.9
              }
              Item { Layout.fillWidth: true }
              OmarchyUi.BorderSurface {
                implicitWidth: lBadgeTxt.implicitWidth + Style.space(12)
                implicitHeight: Style.space(20)
                radius: Style.cornerRadius
                readonly property color badgeTone: root.setupInfo.llm_ready ? root.okColor : root.muted
                color: Qt.rgba(badgeTone.r, badgeTone.g, badgeTone.b, root.dark ? 0.22 : 0.12)
                borderSpec: Border.flat(Qt.rgba(badgeTone.r, badgeTone.g, badgeTone.b, 0.45), Style.normalBorderWidth)
                Text {
                  id: lBadgeTxt
                  anchors.centerIn: parent
                  text: root.setupInfo.llm_ready ? root.tr("settings.status_ready") : (root.lProvider === "none" ? root.tr("settings.status_disabled") : root.tr("settings.status_pending"))
                  textFormat: Text.PlainText
                  color: parent.badgeTone
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.weight: Font.DemiBold
                }
              }
            }

            // Presets rápidos de LLM
            Flow {
              Layout.fillWidth: true
              spacing: Style.space(6)
              Repeater {
                model: root.llmPresets
                LibraryButton {
                  required property var modelData
                  objectName: "llmPreset_" + modelData.id
                  subtle: false
                  selected: root.isLlmPresetActive(modelData)
                  text: modelData.name
                  foreground: root.foreground; accent: root.accent
                  font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  implicitHeight: Style.space(26)
                  onClicked: root.applyLlmPreset(modelData)
                }
              }
              LibraryButton {
                visible: root.lShowSshOption && root.lProvider === "openclaw_ssh"
                subtle: false; selected: true; text: "OpenClaw SSH"
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.caption
                implicitHeight: Style.space(26)
              }
              LibraryButton {
                visible: root.lShowSshOption && root.lProvider === "hermes_ssh"
                subtle: false; selected: true; text: "Hermes SSH"
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.caption
                implicitHeight: Style.space(26)
              }
            }

            // Campos dinâmicos LLM: OpenAI-compatible
            ColumnLayout {
              visible: root.lProvider === "openai_compatible"
              Layout.fillWidth: true; spacing: Style.space(8)
              GridLayout {
                Layout.fillWidth: true; columns: 2; columnSpacing: Style.space(10); rowSpacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.base_url"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: lOpenaiUrlField; objectName: "lOpenaiUrlField"; Layout.fillWidth: true; text: root.lOpenaiBaseUrl
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.lOpenaiBaseUrl = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lOpenaiUrlField.activeFocus, lOpenaiUrlField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lOpenaiUrlField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: lOpenaiModelField; objectName: "lOpenaiModelField"; Layout.fillWidth: true; text: root.lOpenaiModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.lOpenaiModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lOpenaiModelField.activeFocus, lOpenaiModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lOpenaiModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
              }
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.lHasOpenaiKey && !root.lClearOpenaiKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { visible: root.lClearOpenaiKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: lOpenaiKeyField; objectName: "lOpenaiKeyField"; Layout.fillWidth: true; text: root.lOpenaiKey; echoMode: TextInput.Password
                    placeholderText: root.lHasOpenaiKey && !root.lClearOpenaiKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.lOpenaiKey = text; if (text.trim() !== "") root.lClearOpenaiKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lOpenaiKeyField.activeFocus, lOpenaiKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lOpenaiKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  objectName: "lClearOpenaiKeyBtn"
                  visible: root.lHasOpenaiKey && !root.lClearOpenaiKey
                  Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.lOpenaiKey = ""; root.lClearOpenaiKey = true }
                }
              }
            }

            // Campos dinâmicos LLM: Anthropic
            ColumnLayout {
              visible: root.lProvider === "anthropic"
              Layout.fillWidth: true; spacing: Style.space(8)
              GridLayout {
                Layout.fillWidth: true; columns: 2; columnSpacing: Style.space(10); rowSpacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.base_url"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: lAnthUrlField; Layout.fillWidth: true; text: root.lAnthropicBaseUrl
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.lAnthropicBaseUrl = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lAnthUrlField.activeFocus, lAnthUrlField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lAnthUrlField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: lAnthModelField; Layout.fillWidth: true; text: root.lAnthropicModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.lAnthropicModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lAnthModelField.activeFocus, lAnthModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lAnthModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
              }
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.lHasAnthropicKey && !root.lClearAnthropicKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { objectName: "lAnthropicKeyWillClear"; visible: root.lClearAnthropicKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: lAnthKeyField; Layout.fillWidth: true; text: root.lAnthropicKey; echoMode: TextInput.Password
                    placeholderText: root.lHasAnthropicKey && !root.lClearAnthropicKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.lAnthropicKey = text; if (text.trim() !== "") root.lClearAnthropicKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lAnthKeyField.activeFocus, lAnthKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lAnthKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  visible: root.lHasAnthropicKey && !root.lClearAnthropicKey
                  Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.lAnthropicKey = ""; root.lClearAnthropicKey = true }
                }
              }
            }

            // Campos dinâmicos LLM: Groq
            ColumnLayout {
              visible: root.lProvider === "groq"
              Layout.fillWidth: true; spacing: Style.space(8)
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.preferredWidth: Style.space(220); spacing: Style.space(3)
                  Text { text: root.tr("settings.model"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: lGroqModelField; Layout.fillWidth: true; text: root.lGroqModel
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.lGroqModel = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lGroqModelField.activeFocus, lGroqModelField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lGroqModelField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  RowLayout {
                    spacing: Style.space(6)
                    Text { text: root.tr("settings.api_key"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    Text { visible: root.lHasGroqKey && !root.lClearGroqKey; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                    Text { objectName: "lGroqKeyWillClear"; visible: root.lClearGroqKey; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  }
                  TextField {
                    id: lGroqKeyField; Layout.fillWidth: true; text: root.lGroqKey; echoMode: TextInput.Password
                    placeholderText: root.lHasGroqKey && !root.lClearGroqKey ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: { root.lGroqKey = text; if (text.trim() !== "") root.lClearGroqKey = false }
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(lGroqKeyField.activeFocus, lGroqKeyField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lGroqKeyField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                LibraryButton {
                  visible: root.lHasGroqKey && !root.lClearGroqKey
                  Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                  foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                  onClicked: { root.lGroqKey = ""; root.lClearGroqKey = true }
                }
              }
            }

            ColumnLayout {
              visible: root.lProvider === "openclaw_ssh" || root.lProvider === "hermes_ssh"
              Layout.fillWidth: true; spacing: Style.space(3)
              Text { text: root.tr("settings.ssh_host"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
              TextField {
                id: lSshHostField; Layout.fillWidth: true
                text: root.lProvider === "openclaw_ssh" ? root.lOpenclawHost : root.lHermesHost
                color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                onTextEdited: { if (root.lProvider === "openclaw_ssh") root.lOpenclawHost = text; else root.lHermesHost = text }
                background: OmarchyUi.BorderSurface { color: Style.controlFill(lSshHostField.activeFocus, lSshHostField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(lSshHostField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
              }
            }

            Text {
              visible: root.lProvider === "none"
              Layout.fillWidth: true
              text: root.tr("settings.none_llm_hint")
              textFormat: Text.PlainText; wrapMode: Text.Wrap
              color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
            }

            // Ações de LLM
            RowLayout {
              Layout.fillWidth: true
              spacing: Style.space(8)
              LibraryButton {
                objectName: "llmTestButton"
                iconText: "󰤨"
                text: testProcess.running && testProcess.targetSection === "llm" ? root.tr("btn.testing") : root.tr("btn.test_connection")
                enabled: !root.testingAny && !root.savingAny
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                onClicked: root.testSection("llm")
              }
              LibraryButton {
                objectName: "llmSaveButton"
                accentEmphasis: true
                iconText: "󰆓"
                text: saveProcess.running && saveProcess.targetSection === "llm" ? root.tr("btn.saving") : root.tr("btn.save")
                enabled: !root.savingAny && !root.testingAny
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                onClicked: root.saveSection("llm")
              }
              Text {
                objectName: "llmFeedback"
                Layout.fillWidth: true
                visible: root.lFeedback !== ""
                text: root.lFeedback
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                color: root.lFeedbackOk ? root.okColor : root.dangerColor
                font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
              }
            }
          }
        }

        // ---------- CARD 3: INTEGRAÇÕES OPCIONAIS (ZINOM) ----------
        OmarchyUi.BorderSurface {
          objectName: "settingsIntegrationsCard"
          Layout.fillWidth: true
          implicitHeight: integCol.implicitHeight + Style.space(22)
          radius: Style.cornerRadius
          color: Style.normalFillFor(root.foreground, root.accent)
          borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.16), Style.normalBorderWidth)

          ColumnLayout {
            id: integCol
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: Style.space(11)
            spacing: Style.space(8)

            RowLayout {
              Layout.fillWidth: true
              spacing: Style.space(8)
              Text {
                text: root.tr("settings.integrations")
                textFormat: Text.PlainText
                color: root.muted
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 0.9
              }
              Text {
                text: "· Zinom (" + (root.zEnabled ? root.tr("settings.status_ready") : root.tr("settings.status_disabled")) + ")"
                textFormat: Text.PlainText
                color: root.zEnabled ? root.okColor : root.muted
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
              Item { Layout.fillWidth: true }
              LibraryButton {
                objectName: "integrationsToggleBtn"
                subtle: true
                text: root.integrationsExpanded ? root.tr("settings.hide_optional") : root.tr("settings.show_optional")
                iconText: root.integrationsExpanded ? "󰅃" : "󰅀"
                foreground: root.foreground; accent: root.accent
                font.family: root.fontFamily; font.pixelSize: Style.font.caption
                onClicked: root.integrationsExpanded = !root.integrationsExpanded
              }
            }

            ColumnLayout {
              visible: root.integrationsExpanded
              Layout.fillWidth: true
              spacing: Style.space(8)
              Text {
                Layout.fillWidth: true
                text: root.tr("settings.zinom_hint")
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
              }
              RowLayout {
                Layout.fillWidth: true
                Text { Layout.fillWidth: true; text: root.tr("settings.zinom_enable"); textFormat: Text.PlainText; color: root.foreground; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall }
                OmarchyUi.ToggleSwitch {
                  objectName: "zinomEnableSwitch"
                  checked: root.zEnabled
                  foreground: root.foreground; accent: root.accent
                  onToggled: root.zEnabled = !root.zEnabled
                }
              }
              ColumnLayout {
                visible: root.zEnabled
                Layout.fillWidth: true; spacing: Style.space(8)
                ColumnLayout {
                  Layout.fillWidth: true; spacing: Style.space(3)
                  Text { text: root.tr("settings.zinom_endpoint"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                  TextField {
                    id: zEndpointField; Layout.fillWidth: true; text: root.zEndpoint
                    placeholderText: "https://example.com/api/mcp"
                    color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                    onTextEdited: root.zEndpoint = text
                    background: OmarchyUi.BorderSurface { color: Style.controlFill(zEndpointField.activeFocus, zEndpointField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(zEndpointField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                  }
                }
                RowLayout {
                  Layout.fillWidth: true; spacing: Style.space(8)
                  ColumnLayout {
                    Layout.fillWidth: true; spacing: Style.space(3)
                    RowLayout {
                      spacing: Style.space(6)
                      Text { text: root.tr("settings.token"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                      Text { visible: root.zHasToken && !root.zClearToken; text: "· " + root.tr("settings.key_saved_badge"); textFormat: Text.PlainText; color: root.okColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: Font.DemiBold }
                      Text { objectName: "zTokenWillClear"; visible: root.zClearToken; text: "· " + root.tr("settings.key_will_clear"); textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
                    }
                    TextField {
                      id: zTokenField; Layout.fillWidth: true; text: root.zToken; echoMode: TextInput.Password
                      placeholderText: root.zHasToken && !root.zClearToken ? root.tr("settings.key_saved_placeholder") : root.tr("settings.key_enter_placeholder")
                      color: root.foreground; placeholderTextColor: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall; selectByMouse: true
                      onTextEdited: { root.zToken = text; if (text.trim() !== "") root.zClearToken = false }
                      background: OmarchyUi.BorderSurface { color: Style.controlFill(zTokenField.activeFocus, zTokenField.hovered, root.foreground, root.accent); radius: Style.cornerRadius; borderSpec: Border.controlSpec(zTokenField.activeFocus ? "focus" : "normal", root.foreground, root.accent) }
                    }
                  }
                  LibraryButton {
                    visible: root.zHasToken && !root.zClearToken
                    Layout.alignment: Qt.AlignBottom; subtle: true; text: root.tr("btn.clear_key")
                    foreground: root.dangerColor; accent: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption
                    onClicked: { root.zToken = ""; root.zClearToken = true }
                  }
                }
                RowLayout {
                  Layout.fillWidth: true
                  Text { Layout.fillWidth: true; text: root.tr("settings.zinom_calendar"); textFormat: Text.PlainText; color: root.foreground; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall }
                  OmarchyUi.ToggleSwitch {
                    checked: root.zCalendarEnabled
                    foreground: root.foreground; accent: root.accent
                    onToggled: root.zCalendarEnabled = !root.zCalendarEnabled
                  }
                }
              }
              RowLayout {
                Layout.fillWidth: true; spacing: Style.space(8)
                LibraryButton {
                  objectName: "zinomSaveButton"
                  iconText: "󰆓"
                  text: saveProcess.running && saveProcess.targetSection === "zinom" ? root.tr("btn.saving") : root.tr("btn.save")
                  enabled: !root.savingAny && !root.testingAny
                  foreground: root.foreground; accent: root.accent
                  font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                  onClicked: root.saveSection("zinom")
                }
                Text {
                  Layout.fillWidth: true; visible: root.zFeedback !== ""; text: root.zFeedback
                  textFormat: Text.PlainText; wrapMode: Text.Wrap
                  color: root.zFeedbackOk ? root.okColor : root.dangerColor
                  font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
                }
              }
            }
          }
        }
      }

      // ======================== ABA 2: ACESSO POR LABEL ========================
      LibraryAccess {
        id: accessView
        objectName: "libraryAccessView"
        visible: root.activeSection === "access"
        Layout.fillWidth: true
        cliCommand: root.cliCommand
        labels: root.labels
        meetings: root.meetings
        lang: root.lang
        foreground: root.foreground
        background: root.background
        accent: root.accent
        fontFamily: root.fontFamily
        onCopyRequested: function(text) { root.copyRequested(text) }
        onProfilesUpdated: root.accessProfilesChanged()
      }
    }
  }
}
