// Barra compacta de labels da reunião selecionada + gaveta 1-clique para aplicar/remover ou criar label.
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
  property var catalog: []
  property var meetingLabels: []
  property string meetingSlug: ""
  property var cliCommand: ["castanha"]
  property string lang: "pt"
  property color foreground: Commons.Color.popups.text
  property color background: Commons.Color.popups.background
  property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family

  readonly property bool dark: LibraryLogic.isDarkColor(background)
  readonly property color muted: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.66)
  readonly property color dangerColor: dark && Commons.Color.urgent.hslLightness < 0.55 ? Qt.lighter(Commons.Color.urgent, 1.35) : Commons.Color.urgent
  readonly property var appliedObjects: LibraryLogic.meetingLabelObjects(meetingLabels, catalog)
  readonly property bool busy: toggleProcess.running || createProcess.running

  property bool expanded: false
  property string quickName: ""
  property string quickColor: "accent"
  property string feedback: ""
  property bool feedbackOk: true

  signal labelsUpdated(string slug)
  signal catalogUpdated()

  visible: meetingSlug !== ""
  spacing: Style.space(8)

  function tr(key) { return I18N.t(key, lang) }
  function hasLabel(id) {
    return Array.isArray(meetingLabels) && meetingLabels.indexOf(id) >= 0
  }
  function toggleLabel(id, ignoreCreateBusy) {
    if (!meetingSlug || !id || toggleProcess.running || (!ignoreCreateBusy && createProcess.running)) return
    var verb = hasLabel(id) ? "remove" : "add"
    feedback = ""
    toggleProcess.requestedSlug = meetingSlug
    toggleProcess.command = cliCommand.concat(["labels", verb, "--json", "--", meetingSlug, id])
    toggleProcess.running = true
  }
  function createQuickLabel() {
    var clean = quickName.trim()
    if (!clean || busy) return
    feedback = ""
    createProcess.requestedSlug = meetingSlug
    createProcess.command = cliCommand.concat(["labels", "create", "--color", quickColor, "--json", "--", clean])
    createProcess.running = true
  }
  onMeetingSlugChanged: { expanded = false; feedback = "" }

  Process {
    id: toggleProcess
    objectName: "libraryLabelsToggleProcess"
    property string requestedSlug: ""
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok") throw new Error(res.message || root.tr("labels.error"))
        root.feedback = ""
        root.labelsUpdated(requestedSlug)
      } catch (e) {
        root.feedbackOk = false
        root.feedback = String(e.message || "") || root.tr("labels.error")
      }
    }
  }

  Process {
    id: createProcess
    objectName: "libraryLabelsQuickCreateProcess"
    property string requestedSlug: ""
    stdout: StdioCollector {}
    onExited: function(code) {
      try {
        var res = JSON.parse(stdout.text)
        if (code !== 0 || res.status !== "ok" || !res.label) throw new Error(res.message || root.tr("labels.error"))
        root.quickName = ""
        root.feedbackOk = true
        root.feedback = root.tr("labels.created")
        root.catalogUpdated()
        if (requestedSlug && requestedSlug === root.meetingSlug) {
          root.toggleLabel(res.label.id, true)
        }
      } catch (e) {
        root.feedbackOk = false
        root.feedback = String(e.message || "") || root.tr("labels.error")
      }
    }
  }

  // Barra compacta sempre visível no detalhe da reunião
  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(8)

    Text {
      text: "󰌕"
      textFormat: Text.PlainText
      color: root.appliedObjects.length > 0 ? root.accent : root.muted
      font.family: root.fontFamily
      font.pixelSize: Style.font.icon
      Layout.alignment: Qt.AlignVCenter
    }

    Flow {
      Layout.fillWidth: true
      Layout.alignment: Qt.AlignVCenter
      spacing: Style.space(6)

      Text {
        visible: root.appliedObjects.length === 0
        text: root.tr("labels.none_applied")
        textFormat: Text.PlainText
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        height: Style.space(22)
        verticalAlignment: Text.AlignVCenter
      }

      Repeater {
        model: root.appliedObjects
        delegate: OmarchyUi.BorderSurface {
          id: appliedChip
          required property var modelData
          objectName: "meetingLabelChip_" + modelData.id
          readonly property color tone: LibraryLogic.labelColor(modelData.color, root.accent, root.foreground, Commons.Color.warning, Commons.Color.urgent, root.dark)
          implicitWidth: chipRow.implicitWidth + Style.space(14)
          implicitHeight: Style.space(22)
          radius: Style.cornerRadius
          color: Qt.rgba(tone.r, tone.g, tone.b, root.dark ? 0.22 : 0.13)
          borderSpec: Border.flat(Qt.rgba(tone.r, tone.g, tone.b, 0.50), Style.normalBorderWidth)

          Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: Style.space(5)
            Rectangle {
              width: Style.space(6); height: width; radius: width / 2
              color: appliedChip.tone
              anchors.verticalCenter: parent.verticalCenter
            }
            Text {
              text: appliedChip.modelData.name
              textFormat: Text.PlainText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.weight: Font.Medium
              anchors.verticalCenter: parent.verticalCenter
            }
            Text {
              text: "×"
              textFormat: Text.PlainText
              color: root.muted
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }
          }
          MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: root.toggleLabel(appliedChip.modelData.id)
          }
        }
      }
    }

    LibraryButton {
      objectName: "libraryLabelsToggle"
      subtle: !root.expanded
      selected: root.expanded
      text: root.expanded
        ? root.tr("labels.close_manage")
        : (root.appliedObjects.length > 0
          ? root.tr("labels.edit_meeting") + " (" + root.appliedObjects.length + ")"
          : "+ " + root.tr("labels.edit_meeting"))
      iconText: root.expanded ? "󰅃" : "󰅀"
      foreground: root.foreground
      accent: root.accent
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      onClicked: root.expanded = !root.expanded
    }
  }

  // Gaveta expansível: atribuir/remover labels em 1 clique + criar nova label
  OmarchyUi.BorderSurface {
    objectName: "libraryLabelsDrawer"
    visible: root.expanded
    Layout.fillWidth: true
    implicitHeight: drawerCol.implicitHeight + Style.space(20)
    radius: Style.cornerRadius
    color: Style.normalFillFor(root.foreground, root.accent)
    borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

    ColumnLayout {
      id: drawerCol
      anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
      anchors.margins: Style.space(10)
      spacing: Style.space(8)

      Text {
        visible: root.catalog.length === 0
        Layout.fillWidth: true
        text: root.tr("labels.empty_catalog")
        textFormat: Text.PlainText; wrapMode: Text.Wrap
        color: root.muted; font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
      }

      Flow {
        visible: root.catalog.length > 0
        Layout.fillWidth: true
        spacing: Style.space(6)
        Repeater {
          model: root.catalog
          delegate: OmarchyUi.BorderSurface {
            id: pickChip
            required property var modelData
            objectName: "meetingLabelPick_" + modelData.id
            readonly property bool active: root.hasLabel(modelData.id)
            readonly property color tone: LibraryLogic.labelColor(modelData.color, root.accent, root.foreground, Commons.Color.warning, Commons.Color.urgent, root.dark)
            implicitWidth: pickRow.implicitWidth + Style.space(16)
            implicitHeight: Style.space(26)
            radius: Style.cornerRadius
            color: active ? Qt.rgba(tone.r, tone.g, tone.b, root.dark ? 0.25 : 0.16) : Style.normalFillFor(root.foreground, root.accent)
            borderSpec: Border.flat(active ? tone : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.18), Style.normalBorderWidth)
            Row {
              id: pickRow
              anchors.centerIn: parent
              spacing: Style.space(5)
              Rectangle { width: Style.space(7); height: width; radius: width / 2; color: pickChip.tone; anchors.verticalCenter: parent.verticalCenter }
              Text { text: pickChip.modelData.name; textFormat: Text.PlainText; color: root.foreground; font.family: root.fontFamily; font.pixelSize: Style.font.caption; font.weight: pickChip.active ? Font.DemiBold : Font.Normal; anchors.verticalCenter: parent.verticalCenter }
              Text { visible: pickChip.active; text: "󰄬"; textFormat: Text.PlainText; color: pickChip.tone; font.family: root.fontFamily; font.pixelSize: Style.font.caption; anchors.verticalCenter: parent.verticalCenter }
            }
            MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; enabled: !root.busy; onClicked: root.toggleLabel(pickChip.modelData.id) }
          }
        }
      }

      OmarchyUi.PanelSeparator { Layout.fillWidth: true; foreground: root.foreground }

      // Criação rápida de label inline
      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(6)
        TextField {
          id: quickLabelField
          objectName: "meetingLabelQuickInput"
          Layout.fillWidth: true
          text: root.quickName
          placeholderText: root.tr("labels.new_placeholder")
          placeholderTextColor: root.muted
          color: root.foreground
          selectionColor: Style.selectionFillFor(root.foreground, root.accent)
          font.family: root.fontFamily; font.pixelSize: Style.font.bodySmall
          selectByMouse: true
          onTextEdited: root.quickName = text
          onAccepted: root.createQuickLabel()
          background: OmarchyUi.BorderSurface {
            color: Style.controlFill(quickLabelField.activeFocus, quickLabelField.hovered, root.foreground, root.accent)
            radius: Style.cornerRadius
            borderSpec: Border.controlSpec(quickLabelField.activeFocus ? "focus" : "normal", root.foreground, root.accent)
          }
        }
        Row {
          spacing: Style.space(4)
          Repeater {
            model: LibraryLogic.LABEL_COLOR_TOKENS
            Rectangle {
              required property string modelData
              readonly property bool sel: root.quickColor === modelData
              width: Style.space(16); height: width; radius: width / 2
              color: LibraryLogic.labelColor(modelData, root.accent, root.foreground, Commons.Color.warning, Commons.Color.urgent, root.dark)
              border.width: sel ? 2 : 0
              border.color: root.foreground
              MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.quickColor = parent.modelData }
            }
          }
        }
        LibraryButton {
          objectName: "meetingLabelQuickCreateBtn"
          accentEmphasis: true
          text: root.tr("btn.create")
          enabled: root.quickName.trim() !== "" && !root.busy
          foreground: root.foreground; accent: root.accent
          font.family: root.fontFamily; font.pixelSize: Style.font.caption
          onClicked: root.createQuickLabel()
        }
      }

      Text {
        visible: root.feedback !== ""
        Layout.fillWidth: true
        text: root.feedback
        textFormat: Text.PlainText; wrapMode: Text.Wrap
        color: root.feedbackOk ? root.foreground : root.dangerColor
        font.family: root.fontFamily; font.pixelSize: Style.font.caption
      }
    }
  }
}
