import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// One plugin tab of a game: detail panels and tables, fetched when first shown and then paged (and searched).
// A row action asks first and runs only after Yes.
ColumnLayout {
    id: view
    required property var tab   // the TabController
    spacing: 12

    onVisibleChanged: if (visible) tab.ensureLoaded()
    Component.onCompleted: if (visible) tab.ensureLoaded()

    function askAction(block, row, action) {
        confirm.block = block
        confirm.row = row
        confirm.action = action
        confirm.generation = tab.generation
        confirm.question = tab.confirmText(block, row, action)
        if (confirm.question !== "") confirm.open()
    }

    Dialog {
        id: confirm
        objectName: "tabConfirm"
        property int block: -1
        property int row: -1
        property int action: -1
        property int generation: -1
        property string question: ""
        parent: Overlay.overlay
        modal: true
        anchors.centerIn: Overlay.overlay
        padding: 20
        background: Rectangle { radius: Theme.radius; color: Theme.surface2; border.width: 1; border.color: Theme.border }
        header: Txt { text: "Confirm"; font.bold: true; font.pixelSize: 16; padding: 20; bottomPadding: 0 }
        contentItem: Txt { text: confirm.question; wrapMode: Text.Wrap; width: 360; lineHeight: 1.2 }
        footer: DialogButtonBox {
            padding: 16
            spacing: 8
            background: Item { }
            delegate: Btn { }
            standardButtons: Dialog.Yes | Dialog.Cancel
        }
        onOpened: standardButton(Dialog.Cancel).forceActiveFocus()
        onAccepted: {
            if (!view.tab.runAction(generation, block, row, action)) {
                backend.notify("The list changed; choose the action again.", true)
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        visible: view.tab.searchable
        TextField {
            id: search
            objectName: "tabSearch"
            Layout.fillWidth: true
            Layout.maximumWidth: 320
            placeholderText: "Search " + view.tab.title.toLowerCase()
            color: Theme.text
            placeholderTextColor: Theme.muted
            font.family: Theme.family
            font.pixelSize: Theme.body
            selectByMouse: true
            leftPadding: 14
            implicitHeight: 36
            background: Rectangle {
                radius: height / 2
                color: Theme.surface2
                border.width: search.activeFocus ? 2 : 1
                border.color: search.activeFocus ? Theme.accent : Theme.border
            }
            onAccepted: view.tab.search(text)
        }
        Btn { text: "Search"; enabled: view.tab.busy === ""; onClicked: view.tab.search(search.text) }
    }

    Txt {
        Layout.fillWidth: true
        visible: view.tab.text !== ""
        text: view.tab.text
        color: view.tab.error !== "" ? Theme.bad : Theme.muted
        wrapMode: Text.Wrap
    }

    Repeater {
        model: view.tab.blocks
        delegate: ColumnLayout {
            id: block
            required property var modelData
            required property int index
            Layout.fillWidth: true
            spacing: 0

            Repeater {
                model: block.modelData.kind === "detail" ? block.modelData.fields : []
                delegate: RowLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 12
                    Txt { text: modelData[0]; color: Theme.muted; Layout.preferredWidth: 100; Layout.alignment: Qt.AlignTop }
                    Txt { text: modelData[1]; Layout.fillWidth: true; wrapMode: Text.Wrap }
                }
            }

            RowLayout {
                visible: block.modelData.kind === "table"
                Layout.fillWidth: true
                Layout.margins: 12
                spacing: 12
                Repeater {
                    model: block.modelData.kind === "table" ? block.modelData.columns : []
                    delegate: Txt { required property string modelData; Layout.fillWidth: true; Layout.preferredWidth: 1; text: modelData; color: Theme.muted; font.bold: true; elide: Text.ElideRight }
                }
            }
            Repeater {
                model: block.modelData.kind === "table" ? block.modelData.rows : []
                delegate: Rectangle {
                    id: line
                    required property var modelData
                    required property int index
                    Layout.fillWidth: true
                    implicitHeight: cells.implicitHeight + 20
                    color: index % 2 ? Theme.surface : Theme.surface2
                    activeFocusOnTab: true  // so the D-pad can step through the rows and the page scrolls along
                    border.width: activeFocus ? 2 : 0
                    border.color: Theme.text
                    RowLayout {
                        id: cells
                        anchors.fill: parent
                        anchors.margins: 12
                        anchors.topMargin: 10
                        anchors.bottomMargin: 10
                        spacing: 12
                        Repeater {
                            model: line.modelData.cells
                            delegate: Txt {
                                required property string modelData
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                                Layout.alignment: Qt.AlignTop
                                text: modelData
                                wrapMode: Text.Wrap
                            }
                        }
                        Repeater {
                            model: line.modelData.actions
                            delegate: Btn {
                                required property var modelData
                                required property int index
                                Layout.alignment: Qt.AlignTop
                                implicitHeight: 28
                                enabled: view.tab.busy === ""
                                text: modelData.label
                                onClicked: view.askAction(block.index, line.index, index)
                            }
                        }
                    }
                }
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        visible: view.tab.loaded
        Btn { objectName: "tabPrevious"; text: "‹  Previous"; enabled: view.tab.canPrevious; onClicked: view.tab.previousPage() }
        Btn { objectName: "tabNext"; text: "Next  ›"; enabled: view.tab.canNext; onClicked: view.tab.nextPage() }
        Txt { objectName: "tabRange"; Layout.fillWidth: true; text: view.tab.rangeText; color: Theme.muted }
        Btn { text: "Refresh"; enabled: view.tab.busy === ""; onClicked: view.tab.load() }
    }
}
