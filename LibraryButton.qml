import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons
import qs.Ui as OmarchyUi

Button {
  id: control
  property color foreground: Commons.Color.foreground
  property color accent: Commons.Color.accent
  property bool selected: false
  property bool subtle: false
  property bool accentEmphasis: false
  property string iconText: ""
  readonly property color _toneForeground: control.accentEmphasis ? control.accent : control.foreground
  readonly property bool _hot: control.hovered || control.activeFocus
  readonly property var _borderSpec: control.activeFocus
    ? Border.controlSpec("focus", control._toneForeground, control.accent)
    : control.hovered
      ? Border.controlSpec("hover-cursor", control._toneForeground, control.accent)
      : control.selected
        ? Border.controlSpec("selected", control._toneForeground, control.accent)
        : control.subtle
          ? Border.none()
          : Border.controlSpec("normal", control._toneForeground, control.accent)

  font.family: Style.font.family
  font.pixelSize: Style.font.body
  implicitHeight: Math.max(Style.spacing.controlHeight, labelRow.implicitHeight + 2 * Style.spacing.controlPaddingY)
  implicitWidth: labelRow.implicitWidth + 2 * Style.spacing.controlPaddingX + Style.space(4)
  padding: Style.spacing.controlPaddingX
  hoverEnabled: true

  scale: control.down ? 0.97 : 1
  Behavior on scale {
    NumberAnimation {
      duration: Style.duration(160)
      easing.type: Easing.Bezier
      easing.bezierCurve: Style.easeOut
    }
  }

  HoverHandler {
    cursorShape: control.enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
  }

  contentItem: Item {
    readonly property color color: control.selected
      ? Style.selectedStateColor(control._toneForeground, control.accent)
      : control._toneForeground
    implicitWidth: labelRow.implicitWidth
    implicitHeight: labelRow.implicitHeight

    Row {
      id: labelRow
      anchors.centerIn: parent
      spacing: Style.space(6)
      opacity: control.enabled ? 1 : 0.42

      Text {
        visible: control.iconText !== ""
        text: control.iconText
        textFormat: Text.PlainText
        color: control.selected
          ? Style.selectedStateColor(control._toneForeground, control.accent)
          : control._toneForeground
        font.family: control.font.family
        font.pixelSize: Math.max(Style.font.iconSmall, control.font.pixelSize)
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        id: label
        visible: control.text !== ""
        text: control.text
        textFormat: Text.PlainText
        color: control.selected
          ? Style.selectedStateColor(control._toneForeground, control.accent)
          : control._toneForeground
        font.family: control.font.family
        font.pixelSize: control.font.pixelSize
        font.weight: control.selected || control.accentEmphasis ? Font.DemiBold : Font.Normal
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        anchors.verticalCenter: parent.verticalCenter
      }
    }
  }

  background: OmarchyUi.BorderSurface {
    objectName: "libraryButtonSurface"
    radius: Style.cornerRadius
    color: control.down
      ? Style.pressedFillFor(control._toneForeground, control.accent)
      : control.activeFocus
        ? Style.focusFillFor(control._toneForeground, control.accent)
        : control.hovered
          ? Style.hoverFillFor(control._toneForeground, control.accent)
          : control.selected
            ? Style.selectedFillFor(control._toneForeground, control.accent)
            : control.accentEmphasis
              ? Style.hoverFillFor(control.accent, control.accent)
              : control.subtle
                ? "transparent"
                : Style.normalFillFor(control._toneForeground, control.accent)
    borderSpec: control._borderSpec
  }
}
