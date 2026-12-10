import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The open game's achievements from the library database: progress, then unlocked ones with their dates, then locked ones.
ColumnLayout {
    id: view
    readonly property var model: backend.achievements
    spacing: 12

    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        Txt { objectName: "achievementProgress"; text: view.model.progress; font.bold: true; font.pixelSize: 20; visible: view.model.progress !== "" }
        Rectangle {
            visible: view.model.progress !== ""
            Layout.fillWidth: true
            Layout.preferredWidth: 300
            Layout.maximumWidth: 360
            Layout.preferredHeight: 8
            radius: 4
            color: Theme.surface2
            Rectangle { width: parent.width * view.model.percent / 100; height: parent.height; radius: 4; color: Theme.accent }
        }
        Txt { text: view.model.status; color: Theme.muted; Layout.fillWidth: true; elide: Text.ElideRight }
        Btn { objectName: "achievementsRefresh"; text: view.model.busy ? "Refreshing…" : "Refresh"; enabled: !view.model.busy; onClicked: view.model.refresh() }
    }

    Txt {
        objectName: "achievementsText"
        Layout.fillWidth: true
        visible: view.model.text !== ""
        text: view.model.text
        color: view.model.error ? Theme.bad : Theme.muted
        wrapMode: Text.Wrap
    }

    Repeater {
        model: view.model.items
        delegate: Rectangle {
            id: line
            required property var modelData
            required property int index
            Layout.fillWidth: true
            implicitHeight: cells.implicitHeight + 20
            color: index % 2 ? Theme.surface : Theme.surface2
            opacity: modelData.unlocked ? 1 : 0.55
            activeFocusOnTab: true  // so the D-pad can step through the rows and the page scrolls along
            border.width: activeFocus ? 2 : 0
            border.color: Theme.text
            RowLayout {
                id: cells
                anchors.fill: parent
                anchors.margins: 12
                spacing: 12
                Txt { text: line.modelData.unlocked ? "\u2605" : "\u2606"; color: line.modelData.unlocked ? Theme.accent : Theme.muted; Layout.alignment: Qt.AlignTop }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Txt { text: line.modelData.name; font.bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap }
                    Txt { visible: text !== ""; text: line.modelData.description; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap; font.pixelSize: Theme.small }
                }
                Txt { text: line.modelData.when; color: Theme.muted; Layout.alignment: Qt.AlignTop }
            }
        }
    }
}
