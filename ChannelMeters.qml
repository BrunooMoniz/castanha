import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "AudioMeter.js" as MeterLogic

Column {
    id: root
    property var stateData: ({})
    property bool micMuted: false
    property color foreground: Commons.Color.foreground
    property string fontFamily: Style.font.family
    property double nowMs: Date.now()
    readonly property bool recording: stateData.status === "recording"
    readonly property bool paused: stateData.status === "paused"
    readonly property bool dual: stateData.mode !== "mic_only"
    readonly property bool dark: Commons.Color.background.hslLightness < 0.5
    // Papéis semânticos, adaptados à luminosidade do tema, sempre distintos.
    readonly property color micColor: Qt.hsla(0.52, 0.68, dark ? 0.69 : 0.32, 1)
    readonly property color callColor: Qt.hsla(0.10, 0.83, dark ? 0.71 : 0.33, 1)
    spacing: Style.space(8)
    Timer { interval: 120; repeat: true; running: root.visible; onTriggered: root.nowMs = Date.now() }
    Repeater {
        model: 2
        delegate: BorderSurface {
            id: channel
            required property int index
            readonly property var modelData: index === 0
                ? {label: "Seu microfone", device: root.stateData.mic_device_name || "Microfone selecionado",
                   peak: root.stateData.mic_peak || 0, stamp: root.stateData.mic_peak_updated_at || 0,
                   muted: root.micMuted, enabled: true, tone: root.micColor}
                : {label: "Áudio da chamada", device: root.stateData.call_device_name || "Saída de áudio selecionada",
                   peak: root.stateData.call_peak || 0, stamp: root.stateData.call_peak_updated_at || 0,
                   muted: false, enabled: root.dual, tone: root.callColor}
            readonly property bool fresh: MeterLogic.isFresh(modelData.stamp, Math.max(root.nowMs, Date.now()), root.recording)
            readonly property bool live: fresh && modelData.enabled && !modelData.muted
            readonly property real level: MeterLogic.visualLevel(modelData.peak)
            width: root.width
            height: Style.space(82)
            radius: Style.cornerRadius
            color: Qt.rgba(modelData.tone.r, modelData.tone.g, modelData.tone.b, 0.07)
            borderSpec: Border.controlSpec("normal", root.foreground, modelData.tone)
            opacity: modelData.enabled ? 1 : 0.55

            Row {
                anchors { left: parent.left; top: parent.top; margins: Style.space(10) }
                spacing: Style.space(6)
                Rectangle {
                    width: Style.space(6)
                    height: width
                    radius: width / 2
                    anchors.verticalCenter: parent.verticalCenter
                    color: channel.live && channel.level > 0 ? channel.modelData.tone : Qt.rgba(channel.modelData.tone.r, channel.modelData.tone.g, channel.modelData.tone.b, 0.35)
                }
                Text {
                    textFormat: Text.PlainText
                    text: channel.modelData.label
                    color: channel.modelData.tone
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                }
            }
            Text {
                textFormat: Text.PlainText
                anchors { right: parent.right; top: parent.top; margins: Style.space(10) }
                text: !channel.modelData.enabled ? "Desativado" : channel.modelData.muted ? "Mudo"
                    : root.paused ? "Pausado" : !root.recording ? "Pronto"
                    : !channel.fresh ? "Sem medição" : channel.level > 0.15 ? "Recebendo áudio"
                    : channel.level > 0 ? "Áudio baixo" : "Silêncio"
                color: channel.live && channel.level > 0.15 ? root.foreground : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.72)
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
            }
            ChannelWaveform {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: Style.space(10); bottomMargin: Style.space(26) }
                height: Style.space(24)
                peak: channel.live ? channel.modelData.peak : 0
                active: channel.live
                ink: channel.modelData.tone
                reduceMotion: Style.reduceMotion
            }
            Text {
                textFormat: Text.PlainText
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: Style.space(10); bottomMargin: Style.space(7) }
                text: channel.modelData.device
                color: root.foreground
                opacity: 0.72
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideMiddle
            }
            // O dispositivo é consultável sem duplicar informação em cada quadro.
            MouseArea { id: hover; anchors.fill: parent; acceptedButtons: Qt.NoButton; hoverEnabled: true }
            PanelToolTip { visible: hover.containsMouse; text: channel.modelData.device; fontFamily: root.fontFamily }
        }
    }
}
