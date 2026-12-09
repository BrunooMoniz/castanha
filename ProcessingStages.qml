import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui as OmarchyUi
import "StageStatus.js" as StageStatus

Row {
    id: root
    property var note: ({})
    property color foreground: Commons.Color.foreground
    property string fontFamily: Style.font.family
    spacing: Style.space(5)
    Repeater {
        model: StageStatus.stages(root.note)
        OmarchyUi.BorderSurface {
            required property var modelData
            width: (root.width - 3 * root.spacing) / 4
            height: Style.space(46)
            radius: Style.cornerRadius
            color: modelData.state === "error"
                ? Qt.rgba(Commons.Color.urgent.r, Commons.Color.urgent.g, Commons.Color.urgent.b, 0.12)
                : modelData.state === "done"
                    ? Style.hoverFillFor(root.foreground, Commons.Color.accent)
                    : Style.normalFillFor(root.foreground, Commons.Color.accent)
            borderSpec: modelData.state === "error"
                ? Border.flat(Qt.rgba(Commons.Color.urgent.r, Commons.Color.urgent.g, Commons.Color.urgent.b, 0.5), Style.normalBorderWidth)
                : modelData.state === "done"
                    ? Border.flat(Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.35), Style.normalBorderWidth)
                    : Border.flat(Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.14), Style.normalBorderWidth)
            Column {
                anchors.centerIn: parent
                spacing: Style.space(3)
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    textFormat: Text.PlainText
                    text: modelData.state === "done" ? "✓" : modelData.state === "error" ? "!" : modelData.state === "removed" ? "−" : "·"
                    color: modelData.state === "error"
                        ? Commons.Color.urgent
                        : modelData.state === "done"
                            ? Commons.Color.accent
                            : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.6)
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: modelData.state === "done" || modelData.state === "error"
                }
                Text {
                    textFormat: Text.PlainText
                    text: modelData.label
                    color: modelData.state === "done" || modelData.state === "error"
                        ? root.foreground
                        : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.68)
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                }
            }
        }
    }
}
