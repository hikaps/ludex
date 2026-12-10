import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Console mode: what is running, for how long, and the two things to do about it. Shown over the whole window.
Rectangle {
    id: page
    objectName: "runningPage"
    color: Theme.bg
    signal backToGame()
    property double now: Date.now()
    property var stopping: ({})  // the game the Stop dialog was opened for
    readonly property var playing: backend.nowPlaying
    readonly property double seconds: Math.max(0, Math.floor((now - (playing.since || now)) / 1000))

    function pad(n) { return (n < 10 ? "0" : "") + n }
    function elapsed(total) {
        var h = Math.floor(total / 3600), m = Math.floor(total % 3600 / 60)
        return h > 0 ? h + ":" + pad(m) + ":" + pad(total % 60) : m + ":" + pad(total % 60)
    }
    function focusDefault() { back.forceActiveFocus(Qt.TabFocusReason) }
    onVisibleChanged: if (visible) { now = Date.now(); Qt.callLater(focusDefault) }

    // The game the dialog asks about quit: never let a Yes land on whatever runs next.
    onPlayingChanged: if (stopConfirm.visible && playing.gameId !== stopping.gameId) stopConfirm.close()

    property string unlock: ""   // the status bar is under this screen, so a new unlock is shown here
    Connections { target: backend; function onUnlocked(text) { page.unlock = text; unlockTimer.restart() } }
    Timer { id: unlockTimer; interval: 10000; onTriggered: page.unlock = "" }
    Timer { running: page.visible; interval: 1000; repeat: true; onTriggered: page.now = Date.now() }

    ColumnLayout {
        anchors.centerIn: parent
        spacing: 16
        Txt { Layout.alignment: Qt.AlignHCenter; text: "NOW PLAYING"; font.pixelSize: 14; font.bold: true; color: Theme.muted }
        Txt {
            objectName: "runningTitle"
            Layout.alignment: Qt.AlignHCenter
            Layout.maximumWidth: page.width - 160
            text: page.playing.title || ""
            font.pixelSize: 44
            font.bold: true
            elide: Text.ElideRight
        }
        Txt { objectName: "runningElapsed"; Layout.alignment: Qt.AlignHCenter; text: page.elapsed(page.seconds); font.pixelSize: 28; color: Theme.muted }
        Txt { objectName: "runningAchievements"; visible: backend.nowPlayingAchievements !== ""; Layout.alignment: Qt.AlignHCenter; text: "Achievements  " + backend.nowPlayingAchievements; font.pixelSize: 20; color: Theme.muted }
        Txt { objectName: "runningUnlock"; visible: page.unlock !== ""; Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: page.width - 160; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; text: "\u2605 " + page.unlock; font.pixelSize: 20; color: Theme.accent }
        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: 24
            spacing: 16
            Btn { id: back; objectName: "backToGame"; primary: true; implicitHeight: 64; implicitWidth: 260; fontSize: 20; text: "Back to game"; onClicked: page.backToGame() }
            Btn { objectName: "stopGame"; implicitHeight: 64; implicitWidth: 260; fontSize: 20; text: "Stop game"; onClicked: { page.stopping = page.playing; stopConfirm.open() } }
        }
    }
    Txt {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 20
        text: "Hold Start + Select in the game to come back here"
        font.pixelSize: 15
        color: Theme.muted
    }

    Dialog {
        id: stopConfirm
        objectName: "stopConfirm"
        parent: Overlay.overlay
        modal: true
        anchors.centerIn: Overlay.overlay
        padding: 20
        background: Rectangle { radius: Theme.radius; color: Theme.surface2; border.width: 1; border.color: Theme.border }
        header: Txt { text: "Stop game"; font.bold: true; font.pixelSize: 18; padding: 20; bottomPadding: 0 }
        contentItem: Txt { text: "Stop " + (page.stopping.title || "the game") + "? Unsaved progress is lost."; wrapMode: Text.Wrap; width: 400; font.pixelSize: 18 }
        footer: DialogButtonBox {
            padding: 16
            spacing: 8
            background: Item { }
            delegate: Btn { }
            standardButtons: Dialog.Yes | Dialog.Cancel
        }
        onOpened: standardButton(Dialog.Cancel).forceActiveFocus(Qt.TabFocusReason)
        onAccepted: if (page.stopping.gameId !== undefined) backend.stopGame(page.stopping.gameId)
        onClosed: page.focusDefault()
    }
}
