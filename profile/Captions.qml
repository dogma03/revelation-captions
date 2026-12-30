pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io

// Session-only selection. Never store a stream, transcript or "enabled" flag
// in the profile, and never expose the transcript through the IPC endpoint.
QtObject {
    id: live
    readonly property bool blocked: WidgetPrefs.presenting || WidgetPrefs.sessionLocked
    property string focusedOutput: ""
    readonly property var pinned: (active || !!line) && WidgetPrefs.captionOutput
        ? Quickshell.screens.find(s => s.name === WidgetPrefs.captionOutput) || null : null
    readonly property bool needsFocus: (active || !!line) && !pinned && Quickshell.screens.length > 1
    property string state: "idle"
    property string activeKey: ""
    property string lastKey: ""
    readonly property bool active: !!activeKey
    property string line: ""
    onBlockedChanged: if (blocked) { lastKey = ""; stop() }

    function display(text, duration) {
        if (blocked) return
        line = text
        expiry.interval = duration
        expiry.restart()
    }
    function stop() {
        activeKey = ""
        expiry.stop()
        line = ""
        state = job.running ? "stopping" : "idle"
        if (job.running) {
            job.write("stop\n")
            deadline.restart()
        }
    }
    function failed(code) {
        activeKey = lastKey = ""
        state = WidgetPrefs.captionMessage(code) ? code : "decode"
        display(WidgetPrefs.captionMessage(state), 4200)
    }
    function start(key, language, target) {
        if (blocked || job.running || active) return
        if (!/^[1-9][0-9]{0,19}-[a-f0-9]{16}$/.test(key)
            || !WidgetPrefs.captionLanguages.includes(language) || !["ru","en","original"].includes(target)) {
            failed("invalid")
            return
        }
        activeKey = lastKey = key
        state = "loading"
        display(WidgetPrefs.captionMessage(state), 3000)
        job.exec(["python3","-IB",Quickshell.shellPath("captions.py"),"start",key,language,target])
    }
    function toggle() {
        Ui.closeAll()
        if (blocked) return
        if (active) stop()
        else if (lastKey) start(lastKey, WidgetPrefs.captionLanguage, WidgetPrefs.captionTarget)
        else {
            const app = DesktopEntries.byId("kiroshi-control")
            const command = app?.command?.length ? Array.from(app.command) : ["kiroshi-control"]
            Quickshell.execDetached(command.concat(["--section","captions"]))
        }
    }
    function request(action) {
        if (action === "stop") stop()
        if (blocked) return '{"state":"private","active":false}'
        if (action === "preview" && !active) {
            display(WidgetPrefs.label("Вот так выглядят субтитры поверх игры.", "This is how captions look over your game."), 4800)
        } else if (action.startsWith("start:")) {
            const parts = action.split(":")
            if (parts.length !== 4) return '{"state":"invalid"}'
            start(parts[1], parts[2], parts[3])
        } else if (!["stop","status","preview"].includes(action)) return '{"state":"invalid"}'
        return JSON.stringify({state, active, key: activeKey || lastKey})
    }

    readonly property Timer expiry: Timer { onTriggered: live.line = "" }
    readonly property Timer deadline: Timer {
        interval: 1200
        onTriggered: if (!live.active && live.job.running) live.job.running = false
    }
    readonly property Process job: Process {
        stdinEnabled: true
        stdout: SplitParser {
            onRead: raw => {
                if (!live.active || live.blocked) return
                let data
                try { data = JSON.parse(raw) } catch(e) { return }
                if (data?.error) live.failed(data.error)
                else if (data?.state === "listening") {
                    live.state = "listening"
                    live.display(WidgetPrefs.captionMessage(live.state), 1900)
                } else if (typeof data?.caption === "string" && data.caption.trim()) {
                    live.display(data.caption, Math.min(7200, Math.max(2600, 900 + data.caption.length * 56)))
                }
            }
        }
        onExited: {
            live.deadline.stop()
            if (live.active) live.failed("decode")
            else if (live.state === "stopping") live.state = "idle"
        }
    }
    readonly property LazyLoader overlay: LazyLoader {
        active: !!live.line && !live.blocked
        source: "CaptionOverlay.qml"
    }
}
