// Castanha na barra do Omarchy.
//
// Regra da casa, e é o ponto do arquivo: nenhuma cor literal. Tudo sai de
// Commons.Color.* e Style.*, que o omarchy-shell re-avalia quando o tema troca. Um
// "#ff5555" aqui vira uma mancha vermelha no catppuccin-latte e some no
// vantablack. Os glifos são os mesmos Material Design que o resto do shell
// usa (󰻂 é o glifo de gravação do próprio Omarchy).

import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import Quickshell.Services.Pipewire
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "DeliveryStatus.js" as DeliveryStatus
import "StageStatus.js" as StageStatus
import "AudioMeter.js" as AudioMeterLogic
import "i18n.js" as I18N

Panel {
  id: root
  moduleName: "io.github.brunoomoniz.castanha"
  ipcTarget: "castanha"

  // Idioma do produto, independente do locale inglês do desktop.
  readonly property string lang: I18N.resolveLanguage(Quickshell.env("CASTANHA_LANG"))

  // ----------------------------------------------------------------- tema
  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  // Esmaecer por alfa, não por Qt.darker: escurecer some no tema claro.
  readonly property color dim: alpha(foreground, 0.72)
  readonly property color faint: alpha(foreground, 0.05)
  readonly property color track: Style.selectedFillFor(foreground, Commons.Color.accent, urgent)

  function alpha(c, a) { return Qt.rgba(c.r, c.g, c.b, a) }
  // A cor "urgente" de vários temas é um vermelho escuro (#a55555 no padrão):
  // sobre o fundo escuro do painel o microfone mudo quase sumia. Em tema
  // escuro a cor de estado clareia; em tema claro, escurece.
  readonly property bool darkPanel: (0.2126 * Commons.Color.popups.background.r + 0.7152 * Commons.Color.popups.background.g
                                     + 0.0722 * Commons.Color.popups.background.b) < 0.5
  function contrasting(c) {
    if (darkPanel) return c.hslLightness < 0.55 ? Qt.lighter(c, 1.45) : c
    return c.hslLightness > 0.48 ? Qt.darker(c, 1.25) : c
  }

  // ---------------------------------------------------------------- estado
  property var stateData: ({})

  readonly property string status: stateData && stateData.status ? stateData.status : "idle"
  readonly property bool isRecording: status === "recording"
  readonly property bool isPaused: status === "paused"
  readonly property bool isProcessing: status === "processing"
  readonly property bool isBusy: isRecording || isPaused

  readonly property var currentMeeting: stateData ? stateData.current_meeting : null
  readonly property var nextMeeting: stateData ? stateData.next_meeting : null
  readonly property var lastResult: DeliveryStatus.projectedLastResult(stateData ? stateData.last_result : null, recentNotes)
  readonly property bool editingNotes: root.textEditing || root.editingCurrent
    || root.renamingSlug !== "" || root.contextSlug !== ""

  IpcHandler {
    enabled: root.manageIpc
    target: "castanha-view"
    function health(): string { return "castanha-gui-v6" }
    function library(): void { root.openLibrary("") }
  }
  readonly property var meeting: isBusy ? currentMeeting : nextMeeting

  // A agenda vem do daemon, que a busca nas contas Google conectadas no Zinom.
  readonly property var upcoming: (stateData && stateData.upcoming_meetings) ? stateData.upcoming_meetings : []
  readonly property string agendaError: (stateData && stateData.agenda_error) ? String(stateData.agenda_error) : ""

  // As notas saem da CLI, que é quem sabe onde o acervo mora.
  property var recentNotes: []
  property string notesLoadError: ""
  property string notesActionError: ""
  property double notesLoadedAt: 0
  property bool showAllDay: false
  property string deleteAudioArmed: ""
  readonly property var timedUpcoming: upcoming.filter(function(m) { return !m.all_day })
  readonly property var dayUpcoming: upcoming.filter(function(m) { return !!m.all_day })
  readonly property color waiting: Qt.hsla(0.10, 0.72, darkPanel ? 0.72 : 0.33, 1)
  property var setupInfo: ({transcription_ready: true, llm_ready: true, needs_setup: false, config_exists: true})
  function openLibrary(slug) { root.close(); library.showMeeting(String(slug || "")) }
  function openSettings(section) { root.close(); library.showSettings(String(section || "models")) }
  LibraryWindow { id: library }


  // Uma reunião aberta por vez. Vazio = nenhuma.
  property string expandedUid: ""

  function toggleExpanded(uid) {
    root.expandedUid = (root.expandedUid === uid) ? "" : String(uid || "")
  }

  property string expandedNoteSlug: ""

  function toggleExpandedNote(slug) {
    root.expandedNoteSlug = (root.expandedNoteSlug === slug) ? "" : String(slug || "")
  }

  // Menu de contexto (botão direito) de uma nota: renomear e apagar.
  // Um por vez, e o "apagar" só arma depois de um primeiro clique.
  property string contextSlug: ""
  property string renamingSlug: ""
  property string deleteArmedSlug: ""

  function openContext(slug) {
    var s = String(slug || "")
    if (root.contextSlug === s) { root.closeContext(); return }
    root.contextSlug = s
    root.renamingSlug = ""
    root.deleteArmedSlug = ""
    root.deleteAudioArmed = ""
  }

  function closeContext() {
    root.contextSlug = ""
    root.renamingSlug = ""
    root.deleteArmedSlug = ""
    root.deleteAudioArmed = ""
  }

  // Nome da gravação avulsa: pode ser digitado antes de começar, e trocado
  // enquanto grava. O painel não inventa título nenhum quando está vazio.
  property string adhocTitle: ""
  property bool editingCurrent: false

  // Enquanto um campo de texto tem o foco, as teclas são dele e não do painel.
  property bool textEditing: false


  readonly property string mode: stateData && stateData.mode ? stateData.mode : "dual"
  readonly property string modeLabel: mode === "mic_only" ? I18N.t("mode.mic_only", lang) : I18N.t("mode.dual", lang)

  // O cronômetro vem do started_at, não do elapsed_seconds do estado: aquele
  // campo só anda quando o daemon está de pé, e a barra não pode depender disso.
  property double nowMs: Date.now()
  readonly property double startedMs: parseIso(stateData ? stateData.started_at : "")
  readonly property int elapsedSeconds: {
    if (!isBusy || startedMs <= 0) return 0
    return Math.max(0, Math.floor((nowMs - startedMs) / 1000))
  }

  function parseIso(text) {
    var s = String(text || "")
    if (s === "") return 0
    // O Python escreve microssegundos; o Date do QML quer milissegundos.
    s = s.replace(/(\.\d{3})\d+/, "$1")
    var ms = Date.parse(s)
    return isFinite(ms) ? ms : 0
  }

  function pad(n) { return (n < 10 ? "0" : "") + n }

  function formatTime(sec) {
    var m = Math.floor(sec / 60), s = sec % 60, h = Math.floor(m / 60)
    m = m % 60
    return h > 0 ? pad(h) + ":" + pad(m) + ":" + pad(s) : pad(m) + ":" + pad(s)
  }

  function formatClock(iso) {
    var ms = parseIso(iso)
    if (ms <= 0) return ""
    var d = new Date(ms)
    return pad(d.getHours()) + ":" + pad(d.getMinutes())
  }

  function formatDuration(sec) {
    var n = Math.round(Number(sec) || 0)
    if (n <= 0) return ""
    if (n < 60) return n + "s"
    var m = Math.floor(n / 60)
    return m + " min"
  }

  // --------------------------------------------------------- microfone vivo
  // O teste de 04/09 gravou 35 minutos de silêncio porque o mic estava mudo no
  // teclado. O painel passa a dizer isso antes, não depois.
  readonly property var micSource: Pipewire.defaultAudioSource
  // Durante captura o nível vem do dispositivo fixado no FFmpeg, não do
  // microfone padrão (que pode mudar no meio da reunião).
  readonly property bool micMuted: !isBusy && micSource && micSource.audio ? micSource.audio.muted : false

  RecordingAudioMeter {
    id: audioMeter
    recording: root.isRecording
    mode: root.mode
    micSource: root.micSource
    audioPeak: root.audioPeakFresh ? Number(stateData.audio_peak) : 0
    micMuted: root.micMuted
  }

  readonly property double audioPeakUpdatedAt: stateData && stateData.audio_peak_updated_at
    ? Number(stateData.audio_peak_updated_at) : 0
  readonly property bool audioPeakFresh: AudioMeterLogic.isFresh(audioPeakUpdatedAt, nowMs, isRecording)

  // ----------------------------------------------------------- diagnósticos
  readonly property string lastAudioStatus: lastResult && lastResult.audio_status ? lastResult.audio_status : "ok"
  readonly property bool lastHadProblem: lastAudioStatus !== "ok" && lastAudioStatus !== "desconhecido"
  readonly property var lastZinom: lastResult ? lastResult.zinom : null
  readonly property int lastZinomErrors: lastZinom && lastZinom.errors ? lastZinom.errors.length : 0

  // ------------------------------------------------------------ apresentação
  readonly property string glyph: {
    if (isRecording) return "󰻂"
    if (isPaused) return "󰏤"
    if (isProcessing) return "󰔟"
    if (micMuted) return "󰍭"
    // O microfone é a identidade do Castanha na barra. Não colide com
    // omarchy.microphone: aquele widget não está no layout, e mesmo que
    // estivesse, o estado mudo dos dois é a mesma verdade.
    return "󰍬"
  }

  readonly property string barText: {
    if (isRecording) return glyph + "  " + formatTime(elapsedSeconds) + "  " + audioMeter.text
    if (isPaused) return glyph + "  " + formatTime(elapsedSeconds)
    if (isProcessing) return glyph + "  " + I18N.t("status.saving", lang)
    // Reunião de amanhã na barra vira letreiro. Só entra o que é iminente.
    if (nextMeetingSoon) {
      var t = String(nextMeeting.title)
      var curto = t.length > 14 ? t.substring(0, 13) + "…" : t
      return "󰻱  " + formatClock(nextMeeting.start) + " " + curto
    }
    return glyph
  }

  // Trinta minutos: perto o bastante para valer o espaço na barra.
  readonly property int minutosParaProxima: {
    if (!nextMeeting || !nextMeeting.start) return -1
    var ms = parseIso(nextMeeting.start)
    if (ms <= 0) return -1
    return Math.round((ms - nowMs) / 60000)
  }
  readonly property bool nextMeetingSoon: !!(nextMeeting && nextMeeting.title)
    && minutosParaProxima >= -5 && minutosParaProxima <= 30

  readonly property string statusLabel: {
    if (isRecording) return I18N.t("status.recording", lang)
    if (isPaused) return I18N.t("status.paused", lang)
    if (isProcessing) return I18N.t("status.saving", lang)
    return I18N.t("status.idle", lang)
  }

  readonly property string heroMeta: {
    if (isRecording || isPaused) return formatTime(elapsedSeconds) + " · " + modeLabel
    if (isProcessing) return I18N.t("hero.processing", lang)
    if (micMuted) return I18N.t("hero.mic_muted", lang)
    if (nextMeetingSoon) return I18N.t("hero.next_meeting", lang).replace("{n}", Math.max(0, minutosParaProxima))
    return I18N.t("hero.ready", lang)
  }

  function run(cmd) { if (root.bar) root.bar.run(cmd) }

  // Altura natural do conteúdo do painel. Serve ao layout (o Flickable) e é o
  // que prova, no teste de QML, que uma seção realmente renderizou em vez de
  // só existir como estado.
  readonly property real contentNaturalHeight: column.implicitHeight + captureControls.implicitHeight

  function openPath(path) {
    if (!path) return
    root.run("xdg-open '" + String(path).replace(/'/g, "'\\''") + "'")
    root.close()
  }

  // Como o Google chama, e como se diz em português.
  function respostaLabel(resposta) {
    if (resposta === "accepted") return I18N.t("rsvp.accepted", lang)
    if (resposta === "declined") return I18N.t("rsvp.declined", lang)
    if (resposta === "tentative") return I18N.t("rsvp.tentative", lang)
    if (resposta === "needsAction") return I18N.t("rsvp.needs_action", lang)
    return ""
  }

  function respostaGlyph(resposta) {
    if (resposta === "accepted") return "󰄬"
    if (resposta === "declined") return "󰅖"
    if (resposta === "tentative") return "󰔟"
    // Círculo vazio para quem ainda não respondeu: a caixa do close-box-outline
    // não desenha nesta fonte e saía como quadrado.
    return "󰄰"
  }

  function intervalo(m) {
    if (!m) return ""
    if (m.all_day) return I18N.t("meeting.all_day", lang)
    var ini = formatClock(m.start)
    var fim = formatClock(m.end)
    return fim && fim !== ini ? I18N.t("meeting.time_range", lang).replace("{start}", ini).replace("{end}", fim) : ini
  }

  // "hoje 10:42", "ontem 18:03", "02/09 14:00".
  function formatWhen(iso) {
    var ms = parseIso(iso)
    if (ms <= 0) return ""
    var d = new Date(ms)
    var hoje = new Date()
    var mesmoDia = function(a, b) {
      return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
    }
    var ontem = new Date(hoje.getTime() - 86400000)
    var hora = pad(d.getHours()) + ":" + pad(d.getMinutes())
    if (mesmoDia(d, hoje)) return I18N.t("when.today", lang).replace("{t}", hora)
    if (mesmoDia(d, ontem)) return I18N.t("when.yesterday", lang).replace("{t}", hora)
    return pad(d.getDate()) + "/" + pad(d.getMonth() + 1) + " " + hora
  }

  // O aviso do Zinom no idioma do painel, e não um triângulo sem legenda.
  function zinomLine(result) { return DeliveryStatus.zinomLine(result, root.lang) }

  function zinomFalhou(result) {
    if (!result || !result.zinom) return false
    var z = result.zinom
    return (z.errors && z.errors.length > 0) || z.status === "error"
  }

  // O diagnóstico chega persistido em português; o enum audio_status é que
  // permite localizar. Sem enum conhecido, mostra a string que veio.
  function audioDiag(note) {
    var st = note && note.audio_status ? String(note.audio_status) : ""
    if (st !== "" && I18N.STRINGS["audio_status." + st]) return I18N.t("audio_status." + st, lang)
    return note && note.audio_diagnostico ? String(note.audio_diagnostico) : ""
  }

  function shellQuote(text) { return "'" + String(text || "").replace(/'/g, "'\\''") + "'" }

  function toggleRecording() {
    if (root.isBusy) {
      run("castanha stop")
    } else {
      // Gravação avulsa com nome escolhido antes de começar; sem nome, o
      // comportamento é o de sempre (agenda ou "Reunião Avulsa").
      var titulo = String(root.adhocTitle || "").trim()
      run(titulo === "" ? "castanha start" : "castanha start --title=" + shellQuote(titulo))
      root.adhocTitle = ""
    }
    root.close()
  }

  Process {
    id: renameProcess
    running: false
    onExited: {
      root.refreshNotes()
      stateFile.reload()
    }
  }

  // Renomear é sobre o título que aparece: o slug é a identidade da reunião e
  // não muda, senão o recibo do Zinom e o job durável perdem o alvo.
  function renameMeeting(slug, titulo) {
    var t = String(titulo || "").trim()
    if (!slug || t === "" || renameProcess.running) return
    renameProcess.command = ["castanha", "rename", String(slug), t]
    renameProcess.running = true
    root.closeContext()
  }

  // A gravação em curso ainda não tem nota: o nome vive no estado até o stop.
  function renameCurrent(titulo) {
    var t = String(titulo || "").trim()
    if (t === "" || renameProcess.running) return
    renameProcess.command = ["castanha", "rename", "current", t]
    renameProcess.running = true
    root.editingCurrent = false
  }

  Process {
    id: deleteMeetingProcess
    running: false
    onExited: {
      root.refreshNotes()
      stateFile.reload()
    }
  }

  // Vai para base_dir/.trash, não para o nada: erro de clique é recuperável.
  function deleteMeeting(slug) {
    if (!slug || deleteMeetingProcess.running) return
    deleteMeetingProcess.command = ["castanha", "delete-meeting", String(slug)]
    deleteMeetingProcess.running = true
    if (root.expandedNoteSlug === slug) root.expandedNoteSlug = ""
    root.closeContext()
  }

  // ------------------------------------------------------------------ dados
  // XDG_STATE_HOME antes de HOME, igual ao get_state_dir() do Python: com a
  // variável definida, a CLI escrevia num acervo e o painel lia noutro — o
  // painel mostrava o estado real da máquina mesmo apontado para um acervo
  // de teste ou de demonstração.
  readonly property string stateDir: (Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")) + "/castanha"

  FileView {
    id: stateFile
    path: root.stateDir + "/state.json"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      try {
        var txt = text()
        if (txt) root.stateData = JSON.parse(txt)
      } catch (e) {}
    }
  }

  Process {
    id: notesProcess
    objectName: "castanhaNotesProcess"
    running: false
    command: ["castanha", "notes", "--json", "--limit", "6"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (root.editingNotes) return
        try {
          var data = JSON.parse(text)
          if (!Array.isArray(data.notes)) throw new Error("Formato inválido")
          root.recentNotes = data.notes
          root.notesLoadError = ""
          root.notesLoadedAt = Date.now()
        } catch (e) {
          root.notesLoadError = "Não foi possível atualizar as reuniões. Os últimos dados foram preservados."
        }
      }
    }
  }

  Process {
    id: setupProcess
    objectName: "castanhaSetupProcess"
    running: false
    command: ["castanha", "status", "--json"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var data = JSON.parse(text)
          if (data && data.setup) root.setupInfo = data.setup
        } catch (e) {}
      }
    }
  }

  function refreshSetup() { if (!setupProcess.running) setupProcess.running = true }

  function refreshNotes() { if (!notesProcess.running) notesProcess.running = true }

  Timer {
    interval: 10000
    running: root.opened
    repeat: true
    onTriggered: if (!root.editingNotes) root.refreshNotes()
  }

  property string syncingSlug: ""

  Process {
    id: syncProcess
    running: false
    onExited: {
      root.syncingSlug = ""
      root.refreshNotes()
    }
  }

  function syncMeeting(slug) {
    if (!slug || syncProcess.running) return
    root.syncingSlug = slug
    syncProcess.command = ["castanha", "sync", slug]
    syncProcess.running = true
  }

  Process {
    id: deleteRecProcess
    objectName: "castanhaDeleteAudioProcess"
    property string requestedSlug: ""
    running: false
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var result = JSON.parse(stdout.text)
        if (code !== 0 || result.status !== "ok") throw new Error("failed")
        root.notesActionError = ""
      } catch (error) {
        root.notesActionError = "Não foi possível apagar o áudio selecionado. Atualize a reunião e tente novamente."
      }
      library.finishRecordingMutation(requestedSlug)
      root.refreshNotes()
    }
  }

  function deleteRecording(slug, filename) {
    if (!slug || deleteRecProcess.running) return
    root.notesActionError = ""
    var note = root.recentNotes.find(function(item) { return item.slug === slug })
    var args = ["castanha", "recordings", "exclude", "--json", "--expected-revision", String(note ? note.recording_revision || 0 : 0), "--", String(slug)]
    if (filename) args.push(String(filename))
    library.prepareRecordingMutation(String(slug))
    deleteRecProcess.requestedSlug = String(slug)
    deleteRecProcess.command = args
    deleteRecProcess.running = true
  }

  Process {
    id: hideProcess
    running: false
  }

  function hideMeeting(meeting) {
    if (!meeting || hideProcess.running) return
    var chave = meeting.series_key || meeting.uid
    if (!chave) return
    // O estado é reescrito pela própria CLI, e o FileView vê na hora.
    hideProcess.command = ["castanha", "agenda", "hide", String(chave), "--title", String(meeting.title || "")]
    hideProcess.running = true
  }

  property string retryingSlug: ""

  Process {
    id: retryProcess
    running: false
    property string requestedSlug: ""
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var envelope = JSON.parse(stdout.text)
        var result = Array.isArray(envelope.results) ? envelope.results[0] : envelope
        if (code !== 0 || !result || ["ok", "success", "partial", "pending", "empty"].indexOf(result.status) < 0)
          throw new Error(result && result.status === "error" && result.message ? result.message : "Não foi possível reprocessar a reunião. Atualize e tente novamente.")
        root.notesActionError = ""
      } catch (error) { root.notesActionError = String(error.message || error) }
      root.retryingSlug = ""
      library.finishRecordingMutation(requestedSlug)
      root.refreshNotes()
      stateFile.reload()
    }
  }

  function retryMeeting(slug) {
    if (!slug || retryProcess.running) return
    root.notesActionError = ""
    library.prepareRecordingMutation(String(slug))
    retryProcess.requestedSlug = String(slug)
    root.retryingSlug = slug
    retryProcess.command = ["castanha", "retry", String(slug), "--json"]
    retryProcess.running = true
  }

  Process {
    id: refreshAgendaProcess
    running: false
    command: ["castanha", "agenda", "refresh", "--json"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        stateFile.reload()
      }
    }
    onExited: {
      stateFile.reload()
    }
  }

  readonly property bool refreshingAgenda: refreshAgendaProcess.running

  function refreshAgenda() {
    if (refreshAgendaProcess.running) return
    refreshAgendaProcess.running = true
  }

  onOpenedChanged: if (opened) {
    stateFile.reload()
    refreshNotes()
    refreshSetup()
  } else {
    root.closeContext()
    root.editingCurrent = false
    root.textEditing = false
  }

  // Relê SEMPRE, e não só com o painel aberto. O estado é escrito de forma
  // atômica (grava .tmp e renomeia por cima), e um observador de arquivo segue
  // o inode antigo depois da primeira troca: sem esta releitura, o painel
  // mostrava a agenda de meia hora atrás, foi o que escondeu o Marco Túlio.
  Timer {
    interval: root.isBusy ? 250 : root.opened ? 1000 : 10000
    running: true
    repeat: true
    onTriggered: {
      root.nowMs = Date.now()
      stateFile.reload()
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // ------------------------------------------------------------ botão da barra
  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.barText
    labelVisible: !root.isBusy
    fixedWidth: root.isBusy ? barChannels.implicitWidth + Style.space(17) : -1
    Row {
      id: barChannels
      anchors.centerIn: parent
      visible: root.isBusy
      spacing: Style.space(7)
      Text {
        textFormat: Text.PlainText
        text: root.glyph + " " + root.formatTime(root.elapsedSeconds)
        color: root.isPaused ? root.foreground : root.contrasting(root.urgent)
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        anchors.verticalCenter: parent.verticalCenter
      }
      ChannelWaveform {
        width: Style.space(30); height: Style.space(15); barCount: 7
        anchors.verticalCenter: parent.verticalCenter
        peak: root.stateData.mic_peak || 0
        active: root.isRecording && !root.micMuted && AudioMeterLogic.isFresh(root.stateData.mic_peak_updated_at, Math.max(root.nowMs, Date.now()), true)
        ink: liveMeters.micColor
        reduceMotion: Style.reduceMotion
      }
      ChannelWaveform {
        width: Style.space(30); height: Style.space(15); barCount: 7
        anchors.verticalCenter: parent.verticalCenter
        visible: root.mode === "dual"
        peak: root.stateData.call_peak || 0
        active: root.isRecording && root.mode === "dual" && AudioMeterLogic.isFresh(root.stateData.call_peak_updated_at, Math.max(root.nowMs, Date.now()), true)
        ink: liveMeters.callColor
        reduceMotion: Style.reduceMotion
      }
    }
    active: root.isRecording
    tooltipText: {
      if (root.isRecording) return I18N.t("bar.tooltip_recording", root.lang).replace("{t}", root.formatTime(root.elapsedSeconds))
      if (root.isPaused) return I18N.t("bar.tooltip_paused", root.lang).replace("{t}", root.formatTime(root.elapsedSeconds))
      if (root.isProcessing) return I18N.t("bar.tooltip_processing", root.lang)
      if (root.micMuted) return I18N.t("bar.tooltip_mic_muted", root.lang)
      if (root.nextMeetingSoon) return I18N.t("bar.tooltip_next_meeting", root.lang).replace("{title}", root.nextMeeting.title).replace("{n}", Math.max(0, root.minutosParaProxima))
      return I18N.t("bar.tooltip_idle", root.lang)
    }

    onPressed: function(btn) {
      root.toggle()
    }
  }

  // ------------------------------------------------------------------ painel
  // Geometria do card do popout, em coordenadas de tela. Só o gerador de
  // capturas usa isto: fotografar a tela inteira arrastaria as janelas de
  // trabalho (e os dados reais dentro delas) para uma imagem pública.
  function cardGeometry() {
    if (!panel || !root.opened) return null
    return Qt.rect(panel.cardOrigin.x, panel.cardOrigin.y,
                   panel.contentWidth, panel.contentHeight)
  }

  KeyboardPanel {
    id: panel
    objectName: "castanhaKeyboardPanel"
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(410))
    contentHeight: panel.fittedContentHeight(captureControls.implicitHeight + panelFlick.contentHeight + libraryFooter.implicitHeight + Style.space(24), Style.space(720))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      // Enquanto um campo de nome está em edição, as teclas são dele: sem isto,
      // digitar "x" no nome apagava a reunião e "j" rolava o painel.
      blocked: root.textEditing
      Keys.priority: Keys.AfterItem

      // Gravar/finalizar exige ativar o botão explícito. Espaço/Enter no
      // fundo do painel não pode iniciar uma captura ao receber foco.
      onCloseRequested: {
        if (root.contextSlug !== "") { root.closeContext(); return }
        root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: captureControls
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: Style.space(8)
        // ---------- Hero ----------
        PanelHero {
          width: parent.width
          title: "Castanha"
          meta: root.heroMeta
          detail: root.isBusy || root.isProcessing ? root.statusLabel.toUpperCase() : ""
          foreground: root.foreground
          fontFamily: root.fontFamily

          iconComponent: Component {
            Item {
              id: heroIcon
              readonly property color ink: root.contrasting(root.isRecording || root.micMuted ? root.urgent : root.foreground)
              width: Style.font.display + Style.space(12)
              height: width

              // Pastilha tingida atrás do ícone: dá fundo próprio ao glifo em qualquer tema.
              Rectangle {
                anchors.fill: parent
                radius: Style.cornerRadius
                color: root.alpha(heroIcon.ink, 0.16)
              }

              Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: root.glyph
                color: heroIcon.ink
                font.family: root.fontFamily
                font.pixelSize: Style.font.display

                // Pulsa só enquanto grava: é o sinal de que está vivo.
                SequentialAnimation on opacity {
                  running: root.isRecording && !Style.reduceMotion
                  loops: Animation.Infinite
                  NumberAnimation { to: 0.35; duration: Style.duration(900); easing.type: Easing.InOutSine }
                  NumberAnimation { to: 1.0; duration: Style.duration(900); easing.type: Easing.InOutSine }
                  onRunningChanged: if (!running) parent.opacity = 1.0
                }
              }
            }
          }
        }

        // ---------- Aviso de microfone mudo ----------
        BorderSurface {
          width: parent.width
          visible: root.micMuted
          implicitHeight: visible ? micWarn.implicitHeight + Style.space(16) : 0
          radius: Style.cornerRadius
          color: root.alpha(root.contrasting(root.urgent), 0.12)
          borderSpec: Border.flat(root.alpha(root.contrasting(root.urgent), 0.45), Style.normalBorderWidth)

          Row {
            id: micWarn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              text: "󰍭"
              color: root.contrasting(root.urgent)
              font.family: root.fontFamily
              font.pixelSize: Style.font.icon
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              width: micWarn.width - Style.space(28)
              text: I18N.t("mic_warning.body", root.lang)
              color: root.contrasting(root.urgent)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
              anchors.verticalCenter: parent.verticalCenter
            }
          }
        }

        // ---------- Banner não-bloqueante de primeiro uso (comunidade) ----------
        BorderSurface {
          objectName: "panelSetupBanner"
          width: parent.width
          visible: !root.isBusy && !root.isProcessing && root.setupInfo && root.setupInfo.needs_setup === true
          implicitHeight: visible ? setupBannerCol.implicitHeight + Style.space(16) : 0
          radius: Style.cornerRadius
          color: Style.hoverFillFor(root.foreground, Commons.Color.accent)
          borderSpec: Border.flat(root.alpha(Commons.Color.accent, 0.42), Style.normalBorderWidth)

          Column {
            id: setupBannerCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            spacing: Style.space(6)

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: I18N.t("setup.banner_body", root.lang)
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Button {
              objectName: "panelSetupButton"
              text: I18N.t("btn.configure_models", root.lang)
              iconText: "󰒓"
              foreground: root.foreground
              accent: Commons.Color.accent
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              bordered: true
              onClicked: root.openSettings("models")
            }
          }
        }

        ChannelMeters {
          id: liveMeters
          width: parent.width
          visible: root.isBusy
          stateData: root.stateData
          micMuted: root.micMuted
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: !root.isBusy && !root.isProcessing
          text: "Microfone e chamada em canais separados"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
        // ---------- Nome da gravação ----------
        // Antes de começar: escolhe o nome da avulsa. Durante: corrige o nome
        // que a nota vai receber quando o stop escrever o Bronze.
        Column {
          width: parent.width
          visible: !root.isProcessing
          spacing: Style.space(4)

          PanelSectionHeader {
            width: parent.width
            text: I18N.t("panel.meeting_name", root.lang)
            foreground: root.foreground
            color: root.dim
            font.letterSpacing: 0.8
            fontFamily: root.fontFamily
          }

          TextField {
            id: nomeField
            width: parent.width
            foreground: root.foreground
            placeholderTextColor: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            verticalPadding: Style.space(6)
            placeholderText: root.isBusy ? I18N.t("field.rename_current", root.lang)
                                         : I18N.t("field.adhoc_name", root.lang)

            // Sem binding em `text`: digitar quebraria o binding e o campo
            // deixaria de acompanhar o estado. Quem manda é a atribuição
            // explícita nas transições, e o rascunho vive em adhocTitle.
            function sincronizar() {
              if (activeFocus) return
              text = root.isBusy && root.currentMeeting && root.currentMeeting.title
                     ? String(root.currentMeeting.title) : root.adhocTitle
            }

            Component.onCompleted: sincronizar()
            onActiveFocusChanged: {
              root.textEditing = activeFocus
              if (!activeFocus) sincronizar()
            }
            onTextChanged: if (!root.isBusy) root.adhocTitle = text
            onAccepted: {
              if (root.isBusy) root.renameCurrent(text)
              else root.toggleRecording()
            }
            Keys.onEscapePressed: { focus = false; root.textEditing = false }

            Connections {
              target: root
              function onStatusChanged() { nomeField.sincronizar() }
              function onCurrentMeetingChanged() { nomeField.sincronizar() }
              function onOpenedChanged() { if (root.opened) nomeField.sincronizar() }
            }
          }
        }

        // ---------- Ação principal ----------
        Button {
          width: parent.width
          text: root.isBusy ? I18N.t("btn.finish_save", root.lang) : I18N.t("btn.start_recording", root.lang)
          iconText: root.isBusy ? "󰓛" : "󰻂"
          enabled: !root.isProcessing
          active: root.isBusy
          foreground: root.isBusy ? root.contrasting(root.urgent) : root.foreground
          accent: root.isBusy ? root.contrasting(root.urgent) : Commons.Color.accent
          fontFamily: root.fontFamily
          bordered: true
          onClicked: root.toggleRecording()
        }

        // ---------- Ações secundárias ----------
        Row {
          width: parent.width
          spacing: Style.spacing.controlGap
          visible: root.isBusy || !!(root.meeting && root.meeting.conference_url)

          Button {
            text: root.isPaused ? "Retomar" : "Pausar"
            visible: root.isBusy
            iconText: root.isPaused ? "󰐊" : "󰏤"
            foreground: root.foreground
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            bordered: true
            anchors.verticalCenter: parent.verticalCenter
            onClicked: root.run(root.isPaused ? "castanha resume" : "castanha pause")
          }

          Button {
            visible: !!(root.meeting && root.meeting.conference_url)
            text: I18N.t("btn.join_call", root.lang)
            iconText: "󰏌"
            foreground: root.foreground
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            bordered: true
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              if (root.meeting && root.meeting.conference_url)
                root.run("xdg-open " + root.shellQuote(root.meeting.conference_url))
              root.close()
            }
          }

          PanelActionButton {
            iconText: "󰉋"
            tooltipText: I18N.t("btn.open_notes_folder", root.lang)
            foreground: root.foreground
            fontFamily: root.fontFamily
            bordered: false
            size: Style.spacing.controlHeight
            anchors.verticalCenter: parent.verticalCenter
            onClicked: { root.openLibrary("") }
          }
        }

      }
      Column {
        id: libraryFooter
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        spacing: Style.space(8)
        PanelSeparator { width: parent.width; foreground: root.foreground }
        Row {
          width: parent.width
          spacing: Style.spacing.controlGap
          Button {
            width: parent.width - settingsFooterBtn.width - parent.spacing
            text: "Abrir Castanha · histórico completo"
            iconText: "󰈙"
            foreground: root.foreground
            fontFamily: root.fontFamily
            bordered: true
            anchors.verticalCenter: parent.verticalCenter
            onClicked: root.openLibrary("")
          }
          PanelActionButton {
            id: settingsFooterBtn
            objectName: "panelSettingsButton"
            iconText: "󰒓"
            tooltipText: I18N.t("btn.settings", root.lang)
            foreground: root.foreground
            fontFamily: root.fontFamily
            bordered: true
            size: Style.spacing.controlHeight
            anchors.verticalCenter: parent.verticalCenter
            onClicked: root.openSettings("models")
          }
        }
      }
      Flickable {
        id: panelFlick
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: captureControls.bottom
        anchors.bottom: libraryFooter.top
        anchors.topMargin: Style.space(12)
        anchors.bottomMargin: Style.space(12)
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        Column {
          id: column
          width: parent.width
          spacing: Style.space(12)


        // ---------- Próximas reuniões ----------
        PanelSeparator { width: parent.width; foreground: root.foreground }

        Column {
          width: parent.width
          spacing: Style.space(4)

          Row {
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: I18N.t("panel.upcoming_meetings", root.lang)
              foreground: root.foreground
              color: root.dim
              font.letterSpacing: 0.8
              fontFamily: root.fontFamily
              anchors.verticalCenter: parent.verticalCenter
              width: Math.max(0, parent.width - btnRefreshAgenda.width - Style.space(8))
              elide: Text.ElideRight
            }

            PanelActionButton {
              id: btnRefreshAgenda
              anchors.verticalCenter: parent.verticalCenter
              iconText: "󰑐"
              tooltipText: root.refreshingAgenda ? I18N.t("agenda.refreshing", root.lang) : I18N.t("agenda.refresh_now", root.lang)
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              enabled: !root.refreshingAgenda
              opacity: root.refreshingAgenda ? 0.6 : 1.0
              onClicked: root.refreshAgenda()

              RotationAnimation on rotation {
                running: root.refreshingAgenda && !Style.reduceMotion
                loops: Animation.Infinite
                from: 0
                to: 360
                duration: Style.duration(900)
                onRunningChanged: if (!running) btnRefreshAgenda.rotation = 0
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            visible: root.timedUpcoming.length === 0
            text: root.agendaError !== "" ? root.agendaError
                                          : (root.refreshingAgenda ? I18N.t("agenda.refreshing", root.lang) : I18N.t("agenda.empty", root.lang))
            color: root.agendaError !== "" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            visible: root.upcoming.length > 0 && root.agendaError !== ""
            text: "󰀦  " + root.agendaError
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          Repeater {
            model: root.timedUpcoming.slice(0, 3)
            MeetingRow {
              required property var modelData
              width: parent.width
              meeting: modelData
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: !!root.stateData.agenda_updated_at && !root.agendaError
          text: "Agenda atualizada " + Math.max(0, Math.floor((root.nowMs / 1000 - (Number(root.stateData.agenda_updated_at) || root.parseIso(root.stateData.agenda_updated_at) / 1000)) / 60)) + " min atrás"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
        Button {
          visible: root.dayUpcoming.length > 0
          text: (root.showAllDay ? "Recolher" : "Mostrar") + " eventos do dia (" + root.dayUpcoming.length + ")"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.showAllDay = !root.showAllDay
        }
        Repeater {
          model: root.showAllDay ? root.dayUpcoming : []
          MeetingRow { required property var modelData; width: parent.width; meeting: modelData }
        }
        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: root.notesActionError !== "" || root.notesLoadError !== "" || (root.recentNotes.length === 0 && root.notesLoadedAt > 0)
          text: root.notesActionError || root.notesLoadError || "Suas reuniões aparecerão aqui após a primeira gravação."
          color: root.notesActionError ? root.contrasting(root.urgent) : root.notesLoadError ? root.waiting : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
        }
        // ---------- Notas recentes ----------
        PanelSeparator {
          width: parent.width
          visible: root.recentNotes.length > 0
          foreground: root.foreground
        }

        Column {
          width: parent.width
          visible: root.recentNotes.length > 0
          spacing: Style.space(4)

          PanelSectionHeader {
            width: parent.width
            text: I18N.t("panel.recent_notes", root.lang)
            foreground: root.foreground
            color: root.dim
            font.letterSpacing: 0.8
            fontFamily: root.fontFamily
          }

          Repeater {
            model: root.recentNotes
            NoteRow {
              required property var modelData
              width: parent.width
              note: modelData
              // O destino do Zinom só vale para a reunião mais recente: é a
              // única que o estado ainda descreve.
            }
          }
        }
      }
    }
  }
}

  // ------------------------------------------------------------------ linhas

  // Uma reunião da agenda: hora, título, e de qual conta ela vem. Clicar entra
  // na chamada quando há link, e abre o evento no Google quando não há.
  // Uma reunião da agenda. O cabeçalho é sempre visível; clicar abre o detalhe
  // com quem vai, onde é e como entrar, aqui dentro, sem mandar para o navegador.
  component MeetingRow: Column {
    id: meetingRow
    property var meeting: null

    readonly property bool aberta: !!meeting && root.expandedUid === meeting.uid
    readonly property var participantes: (meeting && meeting.attendees) ? meeting.attendees : []

    spacing: 0

    // ---- cabeçalho ------------------------------------------------------
    Item {
      id: cabecalho
      width: meetingRow.width
      implicitHeight: rowCol.implicitHeight + Style.space(8)

      BorderSurface {
        anchors.fill: parent
        radius: Style.cornerRadius
        color: meetingRow.aberta
               ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
               : rowHover.containsMouse
                 ? Style.hoverFillFor(root.foreground, Commons.Color.accent)
                 : "transparent"
        borderSpec: rowHover.containsMouse
               ? Border.controlSpec("hover-cursor", root.foreground, Commons.Color.accent)
               : Border.none()
        Behavior on color { ColorAnimation { duration: Style.duration(80) } }
      }

      Column {
        id: rowCol
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Style.space(6)
        anchors.rightMargin: Style.space(6)
        spacing: Style.space(1)

        Row {
          width: parent.width
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: {
              if (!meetingRow.meeting) return ""
              if (meetingRow.meeting.all_day) return I18N.t("meeting.all_day_short", root.lang)
              return root.formatClock(meetingRow.meeting.start)
            }
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            font.bold: true
            width: Style.space(38)
          }

          Text {
            textFormat: Text.PlainText
            text: meetingRow.meeting && meetingRow.meeting.title ? meetingRow.meeting.title : ""
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            elide: Text.ElideRight
            // Hora + dois espaçamentos da Row + o slot do botão: antes faltava um
            // espaçamento e o slot era menor que o botão, que saía cortado à direita.
            width: Math.max(0, parent.width - Style.space(38) - 2 * Style.space(8) - acaoEsconder.width)
          }

          // Slot de largura fixa: o ícone de chamada e o botão de esconder se
          // revezam DENTRO dele, então entrar com o mouse não reflui a linha.
          Item {
            width: acaoEsconder.width
            height: acaoEsconder.height
            anchors.verticalCenter: parent.verticalCenter

            Text {
              anchors.centerIn: parent
              textFormat: Text.PlainText
              opacity: !!(meetingRow.meeting && meetingRow.meeting.conference_url) && !rowHover.containsMouse ? 1 : 0
              text: "󰕧"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              Behavior on opacity { NumberAnimation { duration: Style.duration(120) } }
            }

            PanelActionButton {
              id: acaoEsconder
              anchors.centerIn: parent
              opacity: rowHover.containsMouse ? 1 : 0
              enabled: rowHover.containsMouse
              iconText: "󰈉"
              tooltipText: I18N.t("meeting.hide_series", root.lang)
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.hideMeeting(meetingRow.meeting)
              Behavior on opacity { NumberAnimation { duration: Style.duration(120) } }
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: text !== "" && !meetingRow.aberta
          text: {
            if (!meetingRow.meeting) return ""
            var partes = []
            if (meetingRow.meeting.account) partes.push(meetingRow.meeting.account)
            var n = meetingRow.participantes.length
            if (n > 0) partes.push(I18N.t(n === 1 ? "count.participants_one" : "count.participants_many", root.lang).replace("{n}", n))
            return partes.join(" · ")
          }
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      MouseArea {
        id: rowHover
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.toggleExpanded(meetingRow.meeting ? meetingRow.meeting.uid : "")
      }

      PanelToolTip {
        visible: rowHover.containsMouse && !meetingRow.aberta
        text: I18N.t("tooltip.view_meeting_details", root.lang)
        fontFamily: root.fontFamily
      }
    }

    // ---- detalhe --------------------------------------------------------
    Column {
      id: detalhe
      visible: meetingRow.aberta
      width: meetingRow.width - Style.space(18)
      x: Style.space(12)
      topPadding: Style.space(4)
      bottomPadding: Style.space(8)
      spacing: Style.space(5)

      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: root.intervalo(meetingRow.meeting)
              + (meetingRow.meeting && meetingRow.meeting.calendar_name
                 ? "  ·  " + meetingRow.meeting.calendar_name : "")
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      Text {
        textFormat: Text.PlainText
        width: parent.width
        visible: !!(meetingRow.meeting && meetingRow.meeting.location)
        text: "󰖎  " + (meetingRow.meeting ? String(meetingRow.meeting.location || "") : "")
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      PanelSectionHeader {
        width: parent.width
        visible: meetingRow.participantes.length > 0
        text: meetingRow.participantes.length === 1
              ? I18N.t("panel.participants_one", root.lang)
              : I18N.t("panel.participants_many", root.lang).replace("{n}", meetingRow.participantes.length)
        foreground: root.foreground
        color: root.dim
        font.letterSpacing: 0.8
        fontFamily: root.fontFamily
      }

      Repeater {
        model: meetingRow.participantes

        Item {
          required property var modelData
          width: detalhe.width
          implicitHeight: pessoaNome.implicitHeight + Style.space(3)

          Text {
            id: pessoaResposta
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(16)
            text: root.respostaGlyph(modelData.response)
            color: modelData.response === "declined" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            id: pessoaEstado
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.respostaLabel(modelData.response)
            color: modelData.response === "declined" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            id: pessoaNome
            textFormat: Text.PlainText
            anchors.left: pessoaResposta.right
            anchors.right: pessoaEstado.left
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            text: (modelData.name || modelData.email || "")
                  + (modelData.organizer ? I18N.t("attendee.organizer_suffix", root.lang) : "")
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
          }

          MouseArea {
            id: pessoaHover
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.NoButton
          }

          PanelToolTip {
            visible: pessoaHover.containsMouse && !!modelData.email
            text: modelData.email
            fontFamily: root.fontFamily
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        width: parent.width
        visible: meetingRow.participantes.length === 0
        text: I18N.t("meeting.no_guests", root.lang)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }

      PanelActionFlow {
        width: parent.width
        spacing: Style.space(8)
        topPadding: Style.space(3)

        Button {
          visible: !!(meetingRow.meeting && meetingRow.meeting.conference_url)
          text: I18N.t("btn.join_call", root.lang)
          iconText: "󰕧"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          onClicked: root.openPath(meetingRow.meeting.conference_url)
        }

        Button {
          // Grava este evento, com ou sem link: o uid leva título, participantes
          // e link para a nota; o título vai junto para o caso de a agenda ter
          // mudado desde que o painel abriu.
          text: I18N.t("btn.record_meeting", root.lang)
          iconText: "󰻂"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: !(meetingRow.meeting && meetingRow.meeting.conference_url)
          enabled: !root.isBusy
          onClicked: {
            var tit = (meetingRow.meeting && meetingRow.meeting.title) ? String(meetingRow.meeting.title) : I18N.t("meeting.default_title", root.lang)
            var uid = (meetingRow.meeting && meetingRow.meeting.uid) ? String(meetingRow.meeting.uid) : ""
            var cmd = "castanha start --title='" + tit.replace(/'/g, "'\\''") + "'"
            if (uid) cmd += " --event='" + uid.replace(/'/g, "'\\''") + "'"
            root.run(cmd)
            root.close()
          }
        }

        Button {
          visible: !!(meetingRow.meeting && meetingRow.meeting.html_link)
          text: I18N.t("btn.on_google", root.lang)
          iconText: "󰏌"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.openPath(meetingRow.meeting.html_link)
        }

        Button {
          text: I18N.t("btn.hide_from_castanha", root.lang)
          iconText: "󰈉"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.hideMeeting(meetingRow.meeting)
        }
      }
    }
  }

  // Uma reunião já gravada: clicar expande os detalhes com resumo executivo,
  // participantes, gravações de áudio com atalho de exclusão, e links para notas e transcrição.
  component NoteRow: Column {
    id: noteRow
    property var note: null

    readonly property bool aberta: !!note && root.expandedNoteSlug === note.slug
    readonly property bool noMenu: !!note && root.contextSlug === note.slug
    readonly property bool renomeando: !!note && root.renamingSlug === note.slug
    readonly property bool apagarArmado: !!note && root.deleteArmedSlug === note.slug
    readonly property bool comProblema: !!(note && note.audio_status && note.audio_status !== "ok"
                                           && note.audio_status !== "desconhecido"
                                           && note.audio_status !== "audio_apagado")

    // O destino do Zinom vem do metadata da própria reunião, e não do estado
    // da sessão: assim toda linha sabe o seu, não só a mais recente.
    readonly property var zinomInfo: note && note.zinom ? note.zinom : null
    // Resumo pendente (cota da LLM) vem do metadata, fora do bloco zinom.
    readonly property var statusInfo: ({ zinom: zinomInfo,
                                         summary_status: note && note.summary_status ? note.summary_status : "",
                                         summary_error: note && note.summary_error ? note.summary_error : "" })
    readonly property bool precisaRetry: !!note && !!note.can_retry
    readonly property bool transcrevendo: DeliveryStatus.uploadComplete(note)
    readonly property bool reprocessando: !!note && root.retryingSlug === note.slug
    readonly property bool precisaSync: DeliveryStatus.zinomNeedsSync(note) && !precisaRetry
    readonly property bool sincronizando: !!note && root.syncingSlug === note.slug

    readonly property var participantes: (note && note.attendees) ? note.attendees : []
    readonly property var gravacoes: (note && note.recordings) ? note.recordings : []

    spacing: 0

    // ---- cabeçalho ------------------------------------------------------
    Item {
      id: noteCabecalho
      width: noteRow.width
      implicitHeight: noteCabecalhoCol.implicitHeight + Style.space(8)

      BorderSurface {
        anchors.fill: parent
        radius: Style.cornerRadius
        color: noteRow.aberta || noteRow.noMenu
               ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
               : noteHover.containsMouse
                 ? Style.hoverFillFor(root.foreground, Commons.Color.accent)
                 : "transparent"
        borderSpec: noteHover.containsMouse
               ? Border.controlSpec("hover-cursor", root.foreground, Commons.Color.accent)
               : Border.none()
        Behavior on color { ColorAnimation { duration: Style.duration(80) } }
      }

      Column {
        id: noteCabecalhoCol
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Style.space(6)
        anchors.rightMargin: Style.space(6)
        spacing: Style.space(1)

        Row {
          width: parent.width
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: noteRow.aberta ? "󰅀" : "󰈙"
            color: noteRow.aberta ? root.foreground : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
          }

          Text {
            textFormat: Text.PlainText
            text: noteRow.note && noteRow.note.title ? noteRow.note.title : ""
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            font.bold: noteRow.aberta
            elide: Text.ElideRight
            width: Math.max(0, parent.width - Style.space(24) - 2 * Style.space(8)
                            - Math.max(quando.implicitWidth, Style.space(20)))
          }

          Item {
            width: Math.max(quando.implicitWidth, Style.space(20))
            height: Math.max(quando.implicitHeight, Style.space(20))
            anchors.verticalCenter: parent.verticalCenter

            Text {
              id: quando
              anchors.centerIn: parent
              textFormat: Text.PlainText
              opacity: 1
              text: ""
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              Behavior on opacity { NumberAnimation { duration: Style.duration(120) } }
            }

            // Segunda chance para reprocessar upload / transcrição que falhou
            PanelActionButton {
              id: reprocessar
              anchors.centerIn: parent
              visible: false
              opacity: 0
              enabled: opacity > 0 && !noteRow.reprocessando
              iconText: "󰑐"
              tooltipText: noteRow.reprocessando ? I18N.t("tooltip.reprocessing", root.lang)
                : DeliveryStatus.retryLabel(noteRow.note, root.lang)
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.retryMeeting(noteRow.note ? noteRow.note.slug : "")
              Behavior on opacity { NumberAnimation { duration: Style.duration(120) } }
            }

            // Segunda chance para a reunião que não entrou no Zinom.
            PanelActionButton {
              id: sincronizar
              anchors.centerIn: parent
              visible: false
              opacity: 0
              enabled: opacity > 0 && !noteRow.sincronizando
              iconText: "󰑐"
              tooltipText: noteRow.sincronizando ? I18N.t("zinom.sending", root.lang) : I18N.t("zinom.resend", root.lang)
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.syncMeeting(noteRow.note ? noteRow.note.slug : "")
              Behavior on opacity { NumberAnimation { duration: Style.duration(120) } }
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: !noteRow.aberta
          text: noteRow.note ? [root.formatWhen(noteRow.note.when), noteRow.note.duration_seconds > 0 ? root.formatDuration(noteRow.note.duration_seconds) : ""].filter(function(value) { return value }).join(" · ") : ""
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        // Subtítulo quando fechado: resumo de duração / status / participantes
        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: !noteRow.aberta
          text: (noteRow.reprocessando || noteRow.sincronizando) ? "Retomando etapa pendente…" : StageStatus.status(noteRow.note).label
          color: StageStatus.status(noteRow.note).tone === "error" ? root.contrasting(root.urgent)
            : StageStatus.status(noteRow.note).tone === "waiting" ? root.waiting : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
        }
      }

      MouseArea {
        id: noteHover
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: function(mouse) {
          var slug = noteRow.note ? noteRow.note.slug : ""
          if (mouse.button === Qt.RightButton) root.openContext(slug)
          else root.toggleExpandedNote(slug)
        }
      }

      PanelActionButton {
        anchors.right: parent.right
        anchors.rightMargin: Style.space(4)
        anchors.top: parent.top
        anchors.topMargin: Style.space(3)
        iconText: "⋯"
        tooltipText: "Ações da reunião"
        foreground: root.foreground
        fontFamily: root.fontFamily
        onClicked: root.openContext(noteRow.note ? noteRow.note.slug : "")
      }
      PanelToolTip {
        visible: noteHover.containsMouse && !noteRow.noMenu
        text: noteRow.aberta ? I18N.t("note.collapse_details", root.lang) : I18N.t("note.view_details", root.lang)
        fontFamily: root.fontFamily
      }
    }

    // ---- menu de contexto (botão direito) -------------------------------
    // Duas ações e nada mais: renomear escreve no lugar, e apagar pede um
    // segundo clique antes de mover a reunião para a lixeira.
    Column {
      id: noteMenu
      visible: noteRow.noMenu
      width: noteRow.width - Style.space(18)
      x: Style.space(12)
      topPadding: Style.space(4)
      bottomPadding: Style.space(8)
      spacing: Style.space(5)

      TextField {
        id: renomearField
        visible: noteRow.renomeando
        width: parent.width
        foreground: root.foreground
        placeholderTextColor: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        verticalPadding: Style.space(4)
        placeholderText: I18N.t("field.new_name", root.lang)

        onVisibleChanged: if (visible) {
          text = noteRow.note && noteRow.note.title ? String(noteRow.note.title) : ""
          Qt.callLater(function() { renomearField.forceActiveFocus(); renomearField.selectAll() })
        }
        onActiveFocusChanged: root.textEditing = activeFocus
        onAccepted: root.renameMeeting(noteRow.note ? noteRow.note.slug : "", text)
        Keys.onEscapePressed: { root.textEditing = false; root.renamingSlug = "" }
      }

      PanelActionFlow {
        width: parent.width
        spacing: Style.space(8)

        Button {
          visible: !noteRow.renomeando
          text: I18N.t("btn.rename", root.lang)
          iconText: "󰏫"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          onClicked: root.renamingSlug = noteRow.note ? noteRow.note.slug : ""
        }

        Button {
          visible: noteRow.renomeando
          text: I18N.t("btn.save_name", root.lang)
          iconText: "󰄬"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          onClicked: root.renameMeeting(noteRow.note ? noteRow.note.slug : "", renomearField.text)
        }

        Text {
          width: parent.width
          visible: !!root.deleteAudioArmed && root.deleteAudioArmed.indexOf(noteRow.note.slug + "/") === 0
          text: "O áudio deixará de alimentar a transcrição, o resumo e os insights. Uma cópia local será preservada. A retirada do Zinom não poderá ser desfeita."
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }
        Repeater {
          model: noteRow.gravacoes
          Button {
            required property var modelData
            required property int index
            readonly property string recordingName: String(modelData.filename || "")
            readonly property string armKey: noteRow.note.slug + "/" + recordingName
            text: (root.deleteAudioArmed === armKey ? "Confirmar exclusão" : "Excluir áudio da reunião")
              + (noteRow.gravacoes.length > 1 ? " " + (index + 1) : "")
            enabled: recordingName !== "" && !deleteRecProcess.running
            foreground: root.deleteAudioArmed === armKey ? root.contrasting(root.urgent) : root.foreground
            fontFamily: root.fontFamily
            fontSize: Style.font.caption
            onClicked: {
              if (root.deleteAudioArmed === armKey) {
                root.deleteRecording(noteRow.note.slug, recordingName)
                root.closeContext()
              } else root.deleteAudioArmed = armKey
            }
          }
        }
        Button {
          text: noteRow.apagarArmado ? I18N.t("btn.delete_meeting_confirm", root.lang)
                                     : I18N.t("btn.delete_meeting", root.lang)
          iconText: "󰆴"
          foreground: noteRow.apagarArmado ? root.contrasting(root.urgent) : root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: noteRow.apagarArmado
          enabled: !deleteMeetingProcess.running
          onClicked: {
            var slug = noteRow.note ? noteRow.note.slug : ""
            if (noteRow.apagarArmado) root.deleteMeeting(slug)
            else root.deleteArmedSlug = slug
          }
        }

        Button {
          text: I18N.t("btn.cancel", root.lang)
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.closeContext()
        }
      }
    }

    // ---- detalhe expandido ----------------------------------------------
    Column {
      id: noteDetalhe
      visible: noteRow.aberta
      width: noteRow.width - Style.space(18)
      x: Style.space(12)
      topPadding: Style.space(4)
      bottomPadding: Style.space(10)
      spacing: Style.space(6)

      // Meta: data, duração e modo
      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: {
          if (!noteRow.note) return ""
          var partes = []
          if (noteRow.note.when) partes.push(root.formatWhen(noteRow.note.when))
          if (noteRow.note.duration_seconds > 0) partes.push(root.formatDuration(noteRow.note.duration_seconds))
            if (noteRow.note.mode) partes.push(I18N.t(noteRow.note.mode === "mic_only" ? "meta.mode_mic" : "meta.mode_call", root.lang))
          return partes.join("  ·  ")
        }
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      // Status Zinom
      Text {
        textFormat: Text.PlainText
        width: parent.width
        visible: text !== ""
        text: {
          if (noteRow.sincronizando) return "󰑐  " + I18N.t("zinom.sending", root.lang)
          var linha = root.zinomLine(noteRow.statusInfo)
          if (linha === "") return ""
          return DeliveryStatus.zinomIcon(noteRow.note) + linha
        }
        color: noteRow.precisaSync && !noteRow.sincronizando ? root.urgent : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      ProcessingStages {
        width: parent.width
        note: noteRow.note || ({})
        foreground: root.foreground
        fontFamily: root.fontFamily
      }
      // Diagnóstico de áudio se houver
      Text {
        textFormat: Text.PlainText
        width: parent.width
        visible: text !== ""
        text: DeliveryStatus.processingLine(noteRow.note, root.lang)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      Text {
        textFormat: Text.PlainText
        width: parent.width
        visible: !!(noteRow.note && noteRow.note.audio_diagnostico && noteRow.note.audio_status !== "ok")
        text: noteRow.note && noteRow.note.audio_status === "desconhecido"
          ? I18N.t("note.audio_check_pending", root.lang) : "󰀦  " + root.audioDiag(noteRow.note)
        color: noteRow.note && (noteRow.note.audio_status === "audio_apagado"
          || noteRow.note.audio_status === "desconhecido") ? root.dim : root.urgent
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      // Preview do Resumo Executivo
      Column {
        width: parent.width
        visible: !!(noteRow.note && noteRow.note.summary_preview)
        spacing: Style.space(2)

        PanelSectionHeader {
          width: parent.width
          text: I18N.t("panel.summary", root.lang)
          foreground: root.foreground
          color: root.dim
          font.letterSpacing: 0.8
          fontFamily: root.fontFamily
        }

        BorderSurface {
          width: parent.width
          implicitHeight: summaryText.implicitHeight + Style.space(14)
          color: Style.normalFillFor(root.foreground, Commons.Color.accent)
          borderSpec: Border.flat(root.alpha(root.foreground, 0.12), Style.normalBorderWidth)
          radius: Style.cornerRadius

          Text {
            id: summaryText
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.margins: Style.space(7)
            text: noteRow.note && noteRow.note.summary_preview ? noteRow.note.summary_preview : ""
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
            maximumLineCount: 5
            elide: Text.ElideRight
          }
        }
      }

      // Participantes
      Column {
        width: parent.width
        visible: noteRow.participantes.length > 0
        spacing: Style.space(3)

        PanelSectionHeader {
          width: parent.width
          text: noteRow.participantes.length === 1
                ? I18N.t("panel.participants_one", root.lang)
                : I18N.t("panel.participants_many", root.lang).replace("{n}", noteRow.participantes.length)
          foreground: root.foreground
          color: root.dim
          font.letterSpacing: 0.8
          fontFamily: root.fontFamily
        }

        Repeater {
          model: noteRow.participantes

          Item {
            id: pItem
            required property var modelData
            width: noteDetalhe.width
            implicitHeight: pNome.implicitHeight + Style.space(3)

            Text {
              id: pIcon
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(16)
              text: "󰀉"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Text {
              id: pNome
              textFormat: Text.PlainText
              anchors.left: pIcon.right
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              text: typeof modelData === "string" ? modelData
                    : ((modelData.name || modelData.email || "") + (modelData.organizer ? I18N.t("attendee.organizer_suffix", root.lang) : ""))
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }

            MouseArea {
              id: pHover
              anchors.fill: parent
              hoverEnabled: true
              acceptedButtons: Qt.NoButton
            }

            PanelToolTip {
              visible: pHover.containsMouse && !!(typeof modelData === "object" && modelData.email)
              text: typeof modelData === "object" ? String(modelData.email || "") : ""
              fontFamily: root.fontFamily
            }
          }
        }
      }

      // Gravações de Áudio
      Column {
        width: parent.width
        spacing: Style.space(3)

        PanelSectionHeader {
          width: parent.width
          text: noteRow.gravacoes.length === 1
                ? I18N.t("recordings.header_one", root.lang)
                : (noteRow.gravacoes.length === 0 ? I18N.t("recordings.header_zero", root.lang)
                                                 : I18N.t("recordings.header_many", root.lang).replace("{n}", noteRow.gravacoes.length))
          foreground: root.foreground
          color: root.dim
          font.letterSpacing: 0.8
          fontFamily: root.fontFamily
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: noteRow.gravacoes.length === 0
          text: I18N.t("recordings.deleted_notice", root.lang)
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
        }

        Repeater {
          model: noteRow.gravacoes

          Item {
            id: recItem
            required property var modelData
            width: noteDetalhe.width
            implicitHeight: Math.max(Style.space(24), recFilename.implicitHeight + Style.space(6))

            Rectangle {
              anchors.fill: parent
              radius: Style.cornerRadius
              color: recHover.containsMouse ? root.alpha(root.foreground, 0.05) : "transparent"
            }

            Text {
              id: recIcon
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.leftMargin: Style.space(4)
              anchors.verticalCenter: parent.verticalCenter
              text: "󰓃"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Text {
              id: recFilename
              textFormat: Text.PlainText
              anchors.left: recIcon.right
              anchors.leftMargin: Style.space(6)
              anchors.right: recSize.left
              anchors.rightMargin: Style.space(6)
              anchors.verticalCenter: parent.verticalCenter
              text: modelData.filename || "audio.ogg"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideMiddle
            }

            Text {
              id: recSize
              textFormat: Text.PlainText
              anchors.right: recPlayBtn.left
              anchors.rightMargin: Style.space(4)
              anchors.verticalCenter: parent.verticalCenter
              text: modelData.size_human || ""
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            PanelActionButton {
              id: recPlayBtn
              anchors.right: recDelBtn.left
              anchors.rightMargin: Style.space(2)
              anchors.verticalCenter: parent.verticalCenter
              iconText: "󰐊"
              tooltipText: I18N.t("btn.play_recording", root.lang)
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.openPath(modelData.path)
            }

            PanelActionButton {
              id: recDelBtn
              visible: false
              width: 0
              anchors.right: parent.right
              anchors.rightMargin: Style.space(4)
              anchors.verticalCenter: parent.verticalCenter
              iconText: "󰆴"
              tooltipText: I18N.t("btn.delete_recording", root.lang)
              foreground: root.urgent
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              enabled: !deleteRecProcess.running
              onClicked: root.deleteRecording(noteRow.note ? noteRow.note.slug : "", modelData.filename)
            }

            MouseArea {
              id: recHover
              anchors.fill: parent
              hoverEnabled: true
              acceptedButtons: Qt.NoButton
            }
          }
        }
      }

      // Botões de ação principais (Notas, Transcrição, Pasta)
      PanelActionFlow {
        width: parent.width
        spacing: Style.space(8)
        topPadding: Style.space(4)

        Button {
          visible: !!(noteRow.note && noteRow.note.can_retry)
          text: noteRow.reprocessando ? I18N.t("btn.reprocessing", root.lang) : DeliveryStatus.retryLabel(noteRow.note, root.lang)
          iconText: "󰑐"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          enabled: !root.retryingSlug
          onClicked: root.retryMeeting(noteRow.note ? noteRow.note.slug : "")
        }

        Button {
          visible: noteRow.precisaSync
          text: noteRow.sincronizando ? "Atualizando…" : "Atualizar entrega"
          enabled: !syncProcess.running
          foreground: root.foreground
          fontFamily: root.fontFamily
          bordered: true
          onClicked: root.syncMeeting(noteRow.note ? noteRow.note.slug : "")
        }
        Button {
          text: "Ler reunião completa"
          iconText: "󰈙"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          onClicked: root.openLibrary(noteRow.note ? noteRow.note.slug : "")
        }

        Button {
          visible: !!(noteRow.note && noteRow.note.has_transcript)
          text: I18N.t("btn.transcript", root.lang)
          iconText: "󰗊"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          bordered: true
          onClicked: root.openLibrary(noteRow.note ? noteRow.note.slug : "")
        }

        Button {
          visible: !!(noteRow.note && noteRow.note.bronze_dir)
          text: I18N.t("btn.folder", root.lang)
          iconText: "󰉋"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.openPath(noteRow.note ? noteRow.note.bronze_dir : "")
        }
      }
    }
  }
}
