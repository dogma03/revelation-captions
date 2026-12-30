import QtQuick
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: overlay
    readonly property var display: {
        const screens = Quickshell.screens
        return Captions.pinned || screens.find(s => s.name === Captions.focusedOutput) || Ui.focusedScreen || screens[0] || null
    }
    readonly property bool atTop: WidgetPrefs.captionPosition === "top"
    readonly property int clearance: WidgetPrefs.captionPosition === "hud"
        ? Math.round((display?.height || 720) * 0.145) : Theme.barHeight + 16
    screen: display
    visible: !!display && !!Captions.line && !Captions.blocked
    anchors.top: atTop
    anchors.bottom: !atTop
    margins.top: atTop ? clearance : 0
    margins.bottom: atTop ? 0 : clearance
    implicitWidth: Math.ceil(Math.min((display?.width || 1280) * 0.86, 1100, words.implicitWidth + 44))
    implicitHeight: Math.ceil(words.implicitHeight + 22)
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore
    focusable: false
    mask: Region {}
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "revelation-captions"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

    Rectangle {
        anchors.fill: parent
        radius: Theme.radius
        color: "#df080a10"
        Rectangle {
            x: 6
            width: 3
            height: Math.max(0, parent.height - 18)
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
        Text {
            id: words
            objectName: "captionText"
            width: Math.max(1, overlay.implicitWidth - 40)
            anchors.centerIn: parent
            text: Captions.line
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            horizontalAlignment: Text.AlignHCenter
            font.family: Theme.ui
            font.pixelSize: WidgetPrefs.captionSize
            font.weight: Font.DemiBold
            color: "#ffffff"
        }
    }
}
