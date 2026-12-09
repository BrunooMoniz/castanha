// Controle de acesso por label: perfis determinísticos, preview em tempo real, comando CLI e exportação.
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
  property color foreground: Commons.Color.popups.text
  property color background: Commons.Color.popups.background
  property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family

  readonly property bool dark: LibraryLogic.isDarkColor(background)
  readonly property color muted: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.66)
  readonly property color okColor: LibraryLogic.labelColor("green", accent, foreground, Commons.Color.warning, Commons.Color.urgent, dark)
  readonly property color dangerColor: dark && Commons.Color.urgent.hslLightness < 0.55 ? Qt.lighter(Commons.Color.urgent, 1.35) : Commons.Color.urgent

  property var profiles: []
  property string selectedProfileId: ""
  property bool creatingNew: false
  property string draftId: ""
  property string draftName: ""
  property string draftDescription: ""
  property string draftMode: "allow"
  property var draftAllowed: []
  property var draftDenied: []
  property bool draftIncludeUnlabeled: false
  property string draftExportDir: ""
  property bool deleteArmed: false

  property string feedback: ""
  property bool feedbackOk: true
  property string copyFeedback: ""
  property var liveCheck: null

  readonly property bool busy: listProcess.running || saveProcess.running || deleteProcess.running || exportProcess.running
  readonly property var currentDraftObj: ({
    id: draftId,
    name: draftName,
    description: draftDescription,
    mode: draftMode,
    allowed_labels: draftAllowed,
    denied_labels: draftDenied,
    include_unlabeled: draftIncludeUnlabeled,
    export_dir: draftExportDir
  })
  readonly property bool hasSavedProfile: !creatingNew && selectedProfileId !== ""
  readonly property bool draftDirty: {
    if (creatingNew) return true
    var p = findProfile(selectedProfileId)
    if (!p) return false
    return p.name !== draftName.trim()
      || p.description !== draftDescription.trim()
      || p.mode !== draftMode
      || Boolean(p.include_unlabeled) !== draftIncludeUnlabeled
      || (p.export_dir || "") !== draftExportDir.trim()
      || JSON.stringify(p.allowed_labels || []) !== JSON.stringify(draftAllowed)
      || JSON.stringify(p.denied_labels || []) !== JSON.stringify(draftDenied)
  }
  readonly property var previewCounts: {
    if (hasSavedProfile && !draftDirty && liveCheck && liveCheck.profile && liveCheck.profile.id === selectedProfileId) {
      return {
        total: Number(liveCheck.total_count) || 0,
        allowed: Number(liveCheck.allowed_count) || 0,
        blocked: Number(liveCheck.blocked_count) || 0
      }
    }
    return LibraryLogic.previewAccessCounts(meetings, currentDraftObj)
  }
  readonly property string cliSnippet: hasSavedProfile ? LibraryLogic.profileCliCommand(selectedProfileId) : ""

  signal copyRequested(string text)
  signal profilesUpdated()

  spacing: Style.space(12)

  function tr(key) { return I18N.t(key, lang) }
  function findProfile(id) {
    for (var i = 0; i < profiles.length; i++) if (profiles[i].id === id) return profiles[i]
    return null
  }
  function loadProfiles(keepFeedback) {
    if (listProcess.running) {
      listProcess.pendingReload = true
      if (keepFeedback) listProcess.preserveFeedback = true
      return
    }
    listProcess.pendingReload = false
    listProcess.preserveFeedback = Boolean(keepFeedback)
    listProcess.command = cliCommand.concat(["access", "list", "--json"])
    listProcess.running = true
  }
  function selectProfile(profile, keepFeedback) {
    creatingNew = false
    deleteArmed = false
    if (!keepFeedback) feedback = ""
    if (!profile) {
      selectedProfileId = ""
      draftId = ""
      draftName = ""
      draftDescription = ""
      draftMode = "allow"
      draftAllowed = []
      draftDenied = []
      draftIncludeUnlabeled = false
      draftExportDir = ""
      liveCheck = null
      return
    }
    selectedProfileId = profile.id
    draftId = profile.id
    draftName = profile.name || ""
    draftDescription = profile.description || ""
    draftMode = profile.mode || "allow"
    draftAllowed = (profile.allowed_labels || []).slice()
    draftDenied = (profile.denied_labels || []).slice()
    draftIncludeUnlabeled = Boolean(profile.include_unlabeled)
    draftExportDir = profile.export_dir || ""
    runCheck(profile.id)
  }
  function startNewProfile() {
    creatingNew = true
    selectedProfileId = ""
    deleteArmed = false
    feedback = ""
    liveCheck = null
    draftId = ""
    draftName = ""
    draftDescription = ""
    draftMode = "allow"
    draftAllowed = []
    draftDenied = []
    draftIncludeUnlabeled = false
    draftExportDir = ""
    nameField.forceActiveFocus()
  }
  function toggleListItem(list, id) {
    var next = (list || []).slice()
    var idx = next.indexOf(id)
    if (idx >= 0) next.splice(idx, 1)
    else next.push(id)
    next.sort()
    return next
  }
  function toggleAllowed(id) {
    draftAllowed = toggleListItem(draftAllowed, id)
    if (draftAllowed.indexOf(id) >= 0 && draftDenied.indexOf(id) >= 0) {
      draftDenied = toggleListItem(draftDenied, id)
    }
  }
  function toggleDenied(id) {
    draftDenied = toggleListItem(draftDenied, id)
    if (draftDenied.indexOf(id) >= 0 && draftAllowed.indexOf(id) >= 0) {
      draftAllowed = toggleListItem(draftAllowed, id)
    }
  }
  function runCheck(profileId) {
    if (!profileId) return
    if (checkProcess.running) {
      checkProcess.pendingCheck = true
      return
    }
    checkProcess.pendingCheck = false
    checkProcess.requestedId = profileId
    checkProcess.command = cliCommand.concat(["access", "check", "--json", "--", profileId])
    checkProcess.running = true
  }
  function saveCurrent() {
    if (saveProcess.running || !draftName.trim()) return
    var payload = {
      name: draftName.trim(),
      description: draftDescription.trim(),
      mode: draftMode,
      allowed_labels: draftMode === "allow" ? draftAllowed : [],
      denied_labels: draftDenied,
      include_unlabeled: draftIncludeUnlabeled,
      export_dir: draftExportDir.trim()
    }
    if (!creatingNew && draftId) payload.id = draftId
    feedback = ""
    deleteArmed = false
    saveProcess.pendingStdin = JSON.stringify(payload)
    saveProcess.stdinEnabled = true
    saveProcess.command = cliCommand.concat(["access", "save", "--stdin", "--json"])
    saveProcess.running = true
  }
  function deleteCurrent() {
    if (!hasSavedProfile || deleteProcess.running) return
    if (!deleteArmed) { deleteArmed = true; return }
    deleteArmed = false
    feedback = ""
    deleteProcess.command = cliCommand.concat(["access", "delete", "--json", "--", selectedProfileId])
    deleteProcess.running = true
  }
  function exportCurrent() {
    if (!hasSavedProfile || exportProcess.running || !draftExportDir.trim()) return
    feedback = ""
    exportProcess.command = cliCommand.concat(["access", "export", "--json", "--", selectedProfileId])
    exportProcess.running = true
  }

  Process {
    id: listProcess
    objectName: "libraryAccessListProcess"
    property bool preserveFeedback: false
    property bool pendingReload: false
    stdout: StdioCollector {}
    onExited: function(code) {
      var keepFeedback = preserveFeedback
      var reloadQueued = pendingReload
      preserveFeedback = false
      pendingReload = false
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok" || !Array.isArray(res.profiles)) throw new Error("failed")
        root.profiles = res.profiles
        if (!root.creatingNew) {
          var existing = root.findProfile(root.selectedProfileId)
          if (existing) root.selectProfile(existing, keepFeedback)
          else if (res.profiles.length > 0) root.selectProfile(res.profiles[0], keepFeedback)
          else root.selectProfile(null, keepFeedback)
        }
      } catch (e) {
        root.feedbackOk = false
        root.feedback = root.tr("access.error")
      }
      if (reloadQueued) Qt.callLater(function() { root.loadProfiles(keepFeedback) })
    }
  }

  Process {
    id: saveProcess
    objectName: "libraryAccessSaveProcess"
    property string pendingStdin: ""
    stdinEnabled: true
    stdout: StdioCollector {}
    onStarted: { write(pendingStdin); pendingStdin = ""; stdinEnabled = false }
    onRunningChanged: if (!running) pendingStdin = ""
    onExited: function(code) {
      pendingStdin = ""
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok" || !res.profile) throw new Error(res.message || root.tr("access.error"))
        root.creatingNew = false
        root.selectedProfileId = res.profile.id
        root.draftId = res.profile.id
        root.feedbackOk = true
        root.feedback = root.tr("access.saved_ok")
        root.loadProfiles(true)
        root.profilesUpdated()
      } catch (e) {
        root.feedbackOk = false
        root.feedback = String(e.message || "") || root.tr("access.error")
      }
    }
  }

  Process {
    id: deleteProcess
    objectName: "libraryAccessDeleteProcess"
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok") throw new Error(res.message || root.tr("access.error"))
        root.selectedProfileId = ""
        root.liveCheck = null
        root.feedbackOk = true
        root.feedback = root.tr("access.deleted_ok")
        root.loadProfiles(true)
        root.profilesUpdated()
      } catch (e) {
        root.feedbackOk = false
        root.feedback = String(e.message || "") || root.tr("access.error")
      }
    }
  }

  Process {
    id: checkProcess
    objectName: "libraryAccessCheckProcess"
    property string requestedId: ""
    property bool pendingCheck: false
    stdout: StdioCollector {}
    onRunningChanged: {
      if (!running && pendingCheck) {
        pendingCheck = false
        if (root.selectedProfileId && !root.creatingNew) root.runCheck(root.selectedProfileId)
      }
    }
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code === 0 && res.status === "ok" && requestedId === root.selectedProfileId) {
          root.liveCheck = res
        }
      } catch (e) {}
      if (pendingCheck) {
        pendingCheck = false
        Qt.callLater(function() {
          if (root.selectedProfileId && !root.creatingNew) root.runCheck(root.selectedProfileId)
        })
      }
    }
  }

  Process {
    id: exportProcess
    objectName: "libraryAccessExportProcess"
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok") throw new Error(res.message || root.tr("access.error"))
        root.feedbackOk = true
        root.feedback = root.tr("access.exported_ok")
          .replace("{n}", String(res.exported_count || 0))
          .replace("{r}", String(res.removed_count || 0))
      } catch (e) {
        root.feedbackOk = false
        root.feedback = String(e.message || "") || root.tr("access.error")
      }
    }
  }

  Timer { id: copyReset; interval: 2200; onTriggered: root.copyFeedback = "" }

  // Cabeçalho da seção + botão Novo perfil
  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(8)
    ColumnLayout {
      Layout.fillWidth: true
      spacing: Style.space(2)
      Text {
        text: root.tr("access.title")
        textFormat: Text.PlainText
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        font.letterSpacing: 0.9
      }
      Text {
        Layout.fillWidth: true
        text: root.tr("access.subtitle")
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
      }
    }
    LibraryButton {
      objectName: "accessNewProfileButton"
      accentEmphasis: root.profiles.length === 0
      iconText: "󰐕"
      text: root.tr("access.new_profile")
      foreground: root.foreground
      accent: root.accent
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      onClicked: root.startNewProfile()
    }
  }

  // Lista horizontal de perfis existentes
  Flow {
    Layout.fillWidth: true
    visible: root.profiles.length > 0
    spacing: Style.space(6)
    Repeater {
      model: root.profiles
      LibraryButton {
        required property var modelData
        objectName: "accessProfileChip"
        selected: !root.creatingNew && root.selectedProfileId === modelData.id
        text: modelData.name + " · " + (modelData.mode === "allow" ? root.tr("access.mode_allow") : root.tr("access.mode_all_except"))
        iconText: "󰒃"
        foreground: root.foreground
        accent: root.accent
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        onClicked: root.selectProfile(modelData)
      }
    }
  }

  // Estado vazio
  OmarchyUi.BorderSurface {
    visible: root.profiles.length === 0 && !root.creatingNew
    Layout.fillWidth: true
    implicitHeight: emptyCol.implicitHeight + Style.space(24)
    radius: Style.cornerRadius
    color: Style.normalFillFor(root.foreground, root.accent)
    borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.16), Style.normalBorderWidth)
    ColumnLayout {
      id: emptyCol
      anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
      anchors.margins: Style.space(12)
      spacing: Style.space(8)
      Text {
        Layout.fillWidth: true
        text: root.tr("access.empty")
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
      }
      Text {
        objectName: "accessEmptyFeedback"
        Layout.fillWidth: true
        visible: root.feedback !== ""
        text: root.feedback
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: root.feedbackOk ? root.okColor : root.dangerColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
      }
    }
  }

  // Editor do perfil selecionado ou novo
  OmarchyUi.BorderSurface {
    objectName: "accessProfileEditor"
    visible: root.creatingNew || root.selectedProfileId !== ""
    Layout.fillWidth: true
    implicitHeight: editorCol.implicitHeight + Style.space(24)
    radius: Style.cornerRadius
    color: Style.normalFillFor(root.foreground, root.accent)
    borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

    ColumnLayout {
      id: editorCol
      anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
      anchors.margins: Style.space(12)
      spacing: Style.space(10)

      GridLayout {
        Layout.fillWidth: true
        columns: 2
        columnSpacing: Style.space(10)
        rowSpacing: Style.space(8)

        ColumnLayout {
          Layout.fillWidth: true
          spacing: Style.space(4)
          Text { text: root.tr("access.name"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
          TextField {
            id: nameField
            objectName: "accessNameField"
            Layout.fillWidth: true
            text: root.draftName
            placeholderText: root.tr("access.name_placeholder")
            placeholderTextColor: root.muted
            color: root.foreground
            selectionColor: Style.selectionFillFor(root.foreground, root.accent)
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            selectByMouse: true
            onTextEdited: root.draftName = text
            background: OmarchyUi.BorderSurface {
              color: Style.controlFill(nameField.activeFocus, nameField.hovered, root.foreground, root.accent)
              radius: Style.cornerRadius
              borderSpec: Border.controlSpec(nameField.activeFocus ? "focus" : "normal", root.foreground, root.accent)
            }
          }
        }

        ColumnLayout {
          Layout.fillWidth: true
          spacing: Style.space(4)
          Text { text: root.tr("access.description"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
          TextField {
            id: descField
            objectName: "accessDescField"
            Layout.fillWidth: true
            text: root.draftDescription
            placeholderText: root.tr("access.description_placeholder")
            placeholderTextColor: root.muted
            color: root.foreground
            selectionColor: Style.selectionFillFor(root.foreground, root.accent)
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            selectByMouse: true
            onTextEdited: root.draftDescription = text
            background: OmarchyUi.BorderSurface {
              color: Style.controlFill(descField.activeFocus, descField.hovered, root.foreground, root.accent)
              radius: Style.cornerRadius
              borderSpec: Border.controlSpec(descField.activeFocus ? "focus" : "normal", root.foreground, root.accent)
            }
          }
        }
      }

      // Modo de regra (segmented control Omarchy 4.6)
      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(4)
        Text { text: root.tr("access.mode"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
        OmarchyUi.BorderSurface {
          Layout.fillWidth: true
          implicitHeight: modeRow.implicitHeight + Style.space(6)
          radius: Style.cornerRadius
          color: Style.normalFillFor(root.foreground, root.accent)
          borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.14), Style.normalBorderWidth)
          RowLayout {
            id: modeRow
            anchors.fill: parent
            anchors.margins: Style.space(3)
            spacing: Style.space(4)
            LibraryButton {
              objectName: "accessModeAllow"
              Layout.fillWidth: true
              subtle: true
              implicitHeight: Style.space(28)
              selected: root.draftMode === "allow"
              text: root.tr("access.mode_allow")
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              onClicked: root.draftMode = "allow"
            }
            LibraryButton {
              objectName: "accessModeAllExcept"
              Layout.fillWidth: true
              subtle: true
              implicitHeight: Style.space(28)
              selected: root.draftMode === "all_except"
              text: root.tr("access.mode_all_except")
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              onClicked: root.draftMode = "all_except"
            }
          }
        }
      }

      // Labels permitidas (modo allow)
      ColumnLayout {
        visible: root.draftMode === "allow"
        Layout.fillWidth: true
        spacing: Style.space(5)
        Text { text: root.tr("access.allowed_labels"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
        Text {
          visible: root.labels.length === 0
          text: root.tr("labels.empty_catalog")
          textFormat: Text.PlainText
          color: root.muted
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }
        Flow {
          Layout.fillWidth: true
          visible: root.labels.length > 0
          spacing: Style.space(6)
          Repeater {
            model: root.labels
            OmarchyUi.BorderSurface {
              id: allowChip
              required property var modelData
              readonly property bool active: root.draftAllowed.indexOf(modelData.id) >= 0
              readonly property color dotColor: LibraryLogic.labelColor(modelData.color, root.accent, root.foreground, Commons.Color.warning, Commons.Color.urgent, root.dark)
              implicitWidth: allowChipRow.implicitWidth + Style.space(16)
              implicitHeight: Style.space(26)
              radius: Style.cornerRadius
              color: active ? Qt.rgba(dotColor.r, dotColor.g, dotColor.b, root.dark ? 0.24 : 0.16) : Style.normalFillFor(root.foreground, root.accent)
              borderSpec: Border.flat(active ? dotColor : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.18), Style.normalBorderWidth)
              Row {
                id: allowChipRow
                anchors.centerIn: parent
                spacing: Style.space(6)
                Rectangle { width: Style.space(7); height: width; radius: width / 2; color: allowChip.dotColor; anchors.verticalCenter: parent.verticalCenter }
                Text { text: allowChip.modelData.name; textFormat: Text.PlainText; color: root.foreground; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: allowChip.active ? Font.DemiBold : Font.Normal; anchors.verticalCenter: parent.verticalCenter }
                Text { visible: allowChip.active; text: "󰄬"; textFormat: Text.PlainText; color: allowChip.dotColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; anchors.verticalCenter: parent.verticalCenter }
              }
              MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.toggleAllowed(allowChip.modelData.id) }
            }
          }
        }
      }

      // Labels bloqueadas (sempre vence)
      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(5)
        Text { text: root.tr("access.denied_labels"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
        Flow {
          Layout.fillWidth: true
          visible: root.labels.length > 0
          spacing: Style.space(6)
          Repeater {
            model: root.labels
            OmarchyUi.BorderSurface {
              id: denyChip
              required property var modelData
              readonly property bool active: root.draftDenied.indexOf(modelData.id) >= 0
              readonly property color dotColor: LibraryLogic.labelColor(modelData.color, root.accent, root.foreground, Commons.Color.warning, Commons.Color.urgent, root.dark)
              implicitWidth: denyChipRow.implicitWidth + Style.space(16)
              implicitHeight: Style.space(26)
              radius: Style.cornerRadius
              color: active ? Qt.rgba(root.dangerColor.r, root.dangerColor.g, root.dangerColor.b, root.dark ? 0.24 : 0.14) : Style.normalFillFor(root.foreground, root.accent)
              borderSpec: Border.flat(active ? root.dangerColor : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.18), Style.normalBorderWidth)
              Row {
                id: denyChipRow
                anchors.centerIn: parent
                spacing: Style.space(6)
                Rectangle { width: Style.space(7); height: width; radius: width / 2; color: denyChip.active ? root.dangerColor : denyChip.dotColor; anchors.verticalCenter: parent.verticalCenter }
                Text { text: denyChip.modelData.name; textFormat: Text.PlainText; color: denyChip.active ? root.dangerColor : root.foreground; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: denyChip.active ? Font.DemiBold : Font.Normal; anchors.verticalCenter: parent.verticalCenter }
                Text { visible: denyChip.active; text: "󰅖"; textFormat: Text.PlainText; color: root.dangerColor; font.family: root.fontFamily; font.pixelSize: Style.font.caption; anchors.verticalCenter: parent.verticalCenter }
              }
              MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.toggleDenied(denyChip.modelData.id) }
            }
          }
        }
      }

      // Incluir reuniões sem label + pasta de exportação
      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(10)
        Text {
          Layout.fillWidth: true
          text: root.tr("access.include_unlabeled")
          textFormat: Text.PlainText
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }
        OmarchyUi.ToggleSwitch {
          objectName: "accessIncludeUnlabeled"
          checked: root.draftIncludeUnlabeled
          foreground: root.foreground
          accent: root.accent
          onToggled: root.draftIncludeUnlabeled = !root.draftIncludeUnlabeled
        }
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(4)
        Text { text: root.tr("access.export_dir"); textFormat: Text.PlainText; color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.caption }
        TextField {
          id: exportDirField
          objectName: "accessExportDirField"
          Layout.fillWidth: true
          text: root.draftExportDir
          placeholderText: root.tr("access.export_dir_placeholder")
          placeholderTextColor: root.muted
          color: root.foreground
          selectionColor: Style.selectionFillFor(root.foreground, root.accent)
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          selectByMouse: true
          onTextEdited: root.draftExportDir = text
          background: OmarchyUi.BorderSurface {
            color: Style.controlFill(exportDirField.activeFocus, exportDirField.hovered, root.foreground, root.accent)
            radius: Style.cornerRadius
            borderSpec: Border.controlSpec(exportDirField.activeFocus ? "focus" : "normal", root.foreground, root.accent)
          }
        }
      }

      OmarchyUi.PanelSeparator { Layout.fillWidth: true; foreground: root.foreground }

      // Preview em tempo real + comando CLI + exportação
      OmarchyUi.BorderSurface {
        objectName: "accessPreviewCard"
        Layout.fillWidth: true
        implicitHeight: previewCol.implicitHeight + Style.space(20)
        radius: Style.cornerRadius
        color: Style.hoverFillFor(root.foreground, root.accent)
        borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.16), Style.normalBorderWidth)

        ColumnLayout {
          id: previewCol
          anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
          anchors.margins: Style.space(10)
          spacing: Style.space(8)

          RowLayout {
            Layout.fillWidth: true
            spacing: Style.space(8)
            Text {
              text: root.tr("access.preview_title")
              textFormat: Text.PlainText
              color: root.muted
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              font.letterSpacing: 0.8
            }
            Item { Layout.fillWidth: true }
            OmarchyUi.BorderSurface {
              implicitWidth: allowedBadgeRow.implicitWidth + Style.space(12)
              implicitHeight: Style.space(22)
              radius: Style.cornerRadius
              color: Qt.rgba(root.okColor.r, root.okColor.g, root.okColor.b, root.dark ? 0.22 : 0.14)
              borderSpec: Border.flat(Qt.rgba(root.okColor.r, root.okColor.g, root.okColor.b, 0.55), Style.normalBorderWidth)
              Row {
                id: allowedBadgeRow
                anchors.centerIn: parent
                spacing: Style.space(4)
                Text {
                  objectName: "accessAllowedCount"
                  text: root.tr("access.allowed_count").replace("{n}", String(root.previewCounts.allowed))
                  textFormat: Text.PlainText
                  color: root.okColor
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.weight: Font.DemiBold
                }
              }
            }
            OmarchyUi.BorderSurface {
              implicitWidth: blockedBadgeRow.implicitWidth + Style.space(12)
              implicitHeight: Style.space(22)
              radius: Style.cornerRadius
              color: Qt.rgba(root.dangerColor.r, root.dangerColor.g, root.dangerColor.b, root.dark ? 0.20 : 0.12)
              borderSpec: Border.flat(Qt.rgba(root.dangerColor.r, root.dangerColor.g, root.dangerColor.b, 0.45), Style.normalBorderWidth)
              Row {
                id: blockedBadgeRow
                anchors.centerIn: parent
                spacing: Style.space(4)
                Text {
                  objectName: "accessBlockedCount"
                  text: root.tr("access.blocked_count").replace("{n}", String(root.previewCounts.blocked))
                  textFormat: Text.PlainText
                  color: root.dangerColor
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.weight: Font.DemiBold
                }
              }
            }
            Text {
              text: root.tr("access.total_count").replace("{n}", String(root.previewCounts.total))
              textFormat: Text.PlainText
              color: root.muted
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }

          RowLayout {
            visible: root.cliSnippet !== ""
            Layout.fillWidth: true
            spacing: Style.space(8)
            OmarchyUi.BorderSurface {
              Layout.fillWidth: true
              implicitHeight: cliText.implicitHeight + Style.space(12)
              radius: Style.cornerRadius
              color: root.background
              borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.18), Style.normalBorderWidth)
              Text {
                id: cliText
                objectName: "accessCliSnippet"
                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Style.space(8); anchors.rightMargin: Style.space(8)
                text: root.cliSnippet
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }
            LibraryButton {
              objectName: "accessCopyCliButton"
              iconText: "󰆏"
              text: root.copyFeedback || root.tr("btn.copy_command")
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              onClicked: {
                root.copyRequested(root.cliSnippet)
                root.copyFeedback = root.tr("btn.copied")
                copyReset.restart()
              }
            }
            LibraryButton {
              objectName: "accessExportButton"
              visible: root.draftExportDir.trim() !== ""
              enabled: root.hasSavedProfile && !root.draftDirty && !root.busy
              iconText: "󰈇"
              text: exportProcess.running ? root.tr("btn.exporting") : root.tr("btn.export_now")
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              onClicked: root.exportCurrent()
            }
          }

          Text {
            visible: root.cliSnippet === ""
            Layout.fillWidth: true
            text: root.tr("access.save_first_hint")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: root.muted
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }
      }

      // Botões de ação (Salvar / Excluir) + feedback
      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(8)
        LibraryButton {
          objectName: "accessSaveButton"
          accentEmphasis: true
          iconText: "󰆓"
          text: saveProcess.running ? root.tr("btn.saving") : root.tr("btn.save")
          enabled: root.draftName.trim() !== "" && !root.busy
          foreground: root.foreground
          accent: root.accent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          onClicked: root.saveCurrent()
        }
        LibraryButton {
          objectName: "accessDeleteButton"
          visible: root.hasSavedProfile
          subtle: !root.deleteArmed
          iconText: "󰆴"
          text: root.deleteArmed ? root.tr("btn.confirm_delete") : root.tr("btn.delete")
          enabled: !root.busy
          foreground: root.deleteArmed ? root.dangerColor : root.foreground
          accent: root.deleteArmed ? root.dangerColor : root.accent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          onClicked: root.deleteCurrent()
        }
        Text {
          objectName: "accessFeedback"
          Layout.fillWidth: true
          visible: root.feedback !== ""
          text: root.feedback
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          color: root.feedbackOk ? root.okColor : root.dangerColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }
      }
    }
  }
}
