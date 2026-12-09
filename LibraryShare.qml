// Compartilhar as notas da reunião com os agentes da config (`agents`). Sem agente, não ocupa espaço.
// O pedido vai pelo CLI (`castanha agents share`); o estado (`agents`) pertence a quem instancia.
import QtQuick
import QtQuick.Layouts
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui as OmarchyUi
import "LibraryLogic.js" as LibraryLogic

ColumnLayout {
  id: root
  property var agents: []
  property string meetingSlug: ""
  property bool hasNotes: false
  property var cliCommand: ["castanha"]
  property color foreground: Commons.Color.popups.text
  property color background: Commons.Color.popups.background
  property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family
  readonly property color muted: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.66)
  // Painel recolhido por padrão para escalar com 3+ agentes sem poluir o cabeçalho.
  property bool expanded: false
  // Agente com o painel de confirmação aberto e o público escolhido nele.
  property string openAgent: ""
  property string audience: ""
  property var messages: ({})
  readonly property bool busy: shareProcess.running
  readonly property var sharedAgents: {
    var list = []
    for (var i = 0; i < agents.length; i++) {
      var st = LibraryLogic.shareState(agents[i], meetingSlug)
      if (st) {
        var audLabel = ""
        var auds = agents[i].audiences || []
        for (var j = 0; j < auds.length; j++) if (auds[j].id === st.audience) audLabel = auds[j].label
        list.push({id: agents[i].id, name: agents[i].name, audience: audLabel, auto: !!st.auto})
      }
    }
    return list
  }
  signal changed()
  visible: agents.length > 0 && meetingSlug !== ""
  spacing: Style.space(8)

  function message(slug, text) { var next = Object.assign({}, messages); next[slug] = text; messages = next }
  function open(agent) {
    expanded = true
    openAgent = agent.id
    audience = agent.audiences.length ? agent.audiences[0].id : ""
  }
  function send(agent, remove) {
    if (!meetingSlug || busy) return
    var args = ["agents", "share", "--json"]
    // Valor colado à opção: um público que comece com "-" não vira flag.
    if (remove) args.push("--remove"); else if (audience) args.push("--audience=" + audience)
    shareProcess.requestedSlug = meetingSlug
    shareProcess.command = cliCommand.concat(args, ["--", meetingSlug, agent.id])
    message(meetingSlug, remove ? "Deixando de compartilhar…" : "Compartilhando com " + agent.name + "…")
    openAgent = ""
    shareProcess.running = true
  }
  onMeetingSlugChanged: { openAgent = ""; expanded = false }

  Process {
    id: shareProcess
    objectName: "libraryShareProcess"
    property string requestedSlug: ""
    stdout: StdioCollector {}
    onExited: function(code) {
      var text
      try {
        var result = JSON.parse(stdout.text)
        // Só a recusa explícita traz texto confiável: saída com erro e "ok" no corpo não vira mensagem de sucesso.
        if (code !== 0 || ["ok", "pending"].indexOf(result.status) < 0) throw new Error(result.status === "error" && result.message ? result.message : "")
        text = result.message || "Pronto."
      } catch (error) { text = String(error.message || "") || "Não foi possível falar com o agente. Nada mudou." }
      root.message(requestedSlug, text)
      root.changed()
    }
  }

  // Barra compacta sempre visível: resume quem já recebe em chips limpos e abre a gestão sob demanda.
  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(8)

    Text {
      text: "󱚣"
      textFormat: Text.PlainText
      color: root.sharedAgents.length > 0 ? root.accent : root.muted
      font.family: root.fontFamily
      font.pixelSize: Style.font.icon
      Layout.alignment: Qt.AlignVCenter
    }

    Flow {
      Layout.fillWidth: true
      Layout.alignment: Qt.AlignVCenter
      spacing: Style.space(6)

      Text {
        visible: root.sharedAgents.length === 0
        text: root.hasNotes ? "Nenhum agente recebe esta reunião" : "Agentes: sem notas ainda para compartilhar"
        textFormat: Text.PlainText
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        height: Style.space(22)
        verticalAlignment: Text.AlignVCenter
      }

      Text {
        visible: root.sharedAgents.length > 0
        text: "Agentes:"
        textFormat: Text.PlainText
        color: root.muted
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        height: Style.space(22)
        verticalAlignment: Text.AlignVCenter
      }

      Repeater {
        model: root.sharedAgents
        delegate: OmarchyUi.BorderSurface {
          required property var modelData
          implicitWidth: chipRow.implicitWidth + Style.space(14)
          implicitHeight: Style.space(22)
          radius: Style.cornerRadius
          color: Style.normalFillFor(root.foreground, root.accent)
          borderSpec: Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.16), Style.normalBorderWidth)

          Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: Style.space(5)

            Rectangle {
              width: Style.space(6)
              height: width
              radius: width / 2
              color: root.accent
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              text: modelData.name + (modelData.auto ? " · auto" : modelData.audience ? " · " + modelData.audience : "")
              textFormat: Text.PlainText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.weight: Font.Medium
              anchors.verticalCenter: parent.verticalCenter
            }
          }
        }
      }
    }

    LibraryButton {
      objectName: "libraryShareToggle"
      subtle: !root.expanded
      selected: root.expanded
      text: root.expanded
        ? "Ocultar agentes"
        : (root.sharedAgents.length > 0
          ? "Agentes (" + root.sharedAgents.length + "/" + root.agents.length + ")"
          : "Compartilhar (" + root.agents.length + ")")
      iconText: root.expanded ? "󰅃" : "󰅀"
      foreground: root.foreground
      accent: root.accent
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      onClicked: {
        root.expanded = !root.expanded
        if (!root.expanded) root.openAgent = ""
      }
    }
  }

  // Gaveta expansível: limpa, estruturada e escalável para 3+ agentes.
  OmarchyUi.BorderSurface {
    objectName: "libraryShareDrawer"
    visible: root.expanded
    Layout.fillWidth: true
    implicitHeight: drawerColumn.implicitHeight + Style.space(20)
    radius: Style.cornerRadius
    color: Style.normalFillFor(root.foreground, root.accent)
    borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

    ColumnLayout {
      id: drawerColumn
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      anchors.margins: Style.space(10)
      spacing: Style.space(8)

      Repeater {
        model: root.agents
        ColumnLayout {
          id: agentRow
          required property var modelData
          required property int index
          readonly property var state: LibraryLogic.shareState(modelData, root.meetingSlug)
          Layout.fillWidth: true
          spacing: Style.space(8)

          OmarchyUi.PanelSeparator {
            visible: agentRow.index > 0
            Layout.fillWidth: true
            foreground: root.foreground
          }

          RowLayout {
            Layout.fillWidth: true
            spacing: Style.space(8)

            Rectangle {
              width: Style.space(7)
              height: width
              radius: width / 2
              Layout.alignment: Qt.AlignVCenter
              color: agentRow.modelData.error
                ? Commons.Color.urgent
                : agentRow.state
                  ? root.accent
                  : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.25)
            }

            Text {
              objectName: "libraryShareLine"
              Layout.fillWidth: true
              text: LibraryLogic.shareLine(agentRow.modelData, agentRow.state, root.hasNotes)
              textFormat: Text.PlainText
              wrapMode: Text.Wrap
              color: agentRow.modelData.error ? Commons.Color.urgent : agentRow.state ? root.foreground : root.muted
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            LibraryButton {
              objectName: "libraryShareButton"
              // Reunião que o agente recebe por regra dele: aqui só se mostra, não se desfaz.
              visible: !agentRow.modelData.error && !(agentRow.state && agentRow.state.auto)
              subtle: !!agentRow.state || root.openAgent === agentRow.modelData.id
              text: root.openAgent === agentRow.modelData.id ? "Cancelar" : agentRow.state ? "Deixar de compartilhar" : "Compartilhar com " + agentRow.modelData.name + "…"
              enabled: !root.busy && (!!agentRow.state || root.hasNotes)
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              onClicked: root.openAgent === agentRow.modelData.id ? root.openAgent = "" : agentRow.state ? root.send(agentRow.modelData, true) : root.open(agentRow.modelData)
            }
          }

          OmarchyUi.BorderSurface {
            visible: root.openAgent === agentRow.modelData.id
            Layout.fillWidth: true
            implicitHeight: confirmCol.implicitHeight + Style.space(18)
            radius: Style.cornerRadius
            color: Style.hoverFillFor(root.foreground, root.accent)
            borderSpec: Border.flat(Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.45), Style.normalBorderWidth)

            ColumnLayout {
              id: confirmCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.top: parent.top
              anchors.margins: Style.space(9)
              spacing: Style.space(8)

              Text {
                Layout.fillWidth: true
                text: agentRow.modelData.name + " passa a ler o resumo e a transcrição desta reunião. O áudio não é enviado."
                  + (agentRow.modelData.audiences.length > 1 ? " Escolha quem pode perguntar sobre ela:" : "")
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }

              // Seletor do tamanho do que ele diz, com o botão ao lado: a largura toda da janela fazia parecer um campo de texto.
              RowLayout {
                Layout.fillWidth: true
                spacing: Style.space(8)
                OmarchyUi.Dropdown {
                  objectName: "libraryShareAudience"
                  Layout.preferredWidth: Style.space(320)
                  visible: agentRow.modelData.audiences.length > 1
                  showLabel: false
                  options: agentRow.modelData.audiences.map(function(a) { return {value: a.id, label: a.label} })
                  value: root.audience
                  foreground: root.foreground
                  background: root.background
                  accent: root.accent
                  fontFamily: root.fontFamily
                  onChanged: function(value) { root.audience = String(value) }
                }
                LibraryButton {
                  objectName: "libraryShareConfirm"
                  accentEmphasis: true
                  text: "Compartilhar"
                  iconText: "󰄬"
                  enabled: !root.busy
                  foreground: root.foreground
                  accent: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  onClicked: root.send(agentRow.modelData, false)
                }
                Item { Layout.fillWidth: true }
              }
            }
          }
        }
      }
    }
  }

  Text {
    objectName: "libraryShareFeedback"
    Layout.fillWidth: true
    visible: !!root.messages[root.meetingSlug]
    text: root.messages[root.meetingSlug] || ""
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
