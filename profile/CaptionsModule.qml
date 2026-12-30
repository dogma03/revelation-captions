import QtQuick

Binding {
    target: Captions
    property: "focusedOutput"
    value: SessionFeed.focused?.output || ""
    when: Captions.needsFocus
    Component.onCompleted: Modules.captions = Captions
}
