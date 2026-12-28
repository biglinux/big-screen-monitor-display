"""Control window shared by the tray apps.

An ordinary top-level window (title bar, keyboard focus, closes with Esc):
Wayland compositors do not let a client place a frameless popup next to the
tray icon, so it is only positioned on X11, when the icon geometry is known.
Colours come from the desktop palette, so light and dark themes keep contrast.
"""

import html

from bsmd.i18n import _

from .qt import (QApplication, QButtonGroup, QColor, QFrame, QHBoxLayout, QIcon, QKeySequence, QLabel, QPalette,
                 QPoint, QProgressBar, QPushButton, QRect, QScrollArea, QShortcut, QSize, QTimer, QtCore, QtWidgets,
                 QVBoxLayout, QWidget, Qt)

STYLE = """
QFrame#note, QFrame#message {
    background: palette(alternate-base);
    border: 1px solid palette(mid);
    border-radius: 8px;
}
QFrame#message[error="true"] { border-color: #c62828; }
QLabel#title { font-size: 15px; font-weight: 600; }
QLabel#section { font-weight: 600; padding-top: 6px; }
QLabel#muted { color: @muted; }
QLabel#pill {
    border-radius: 9px;
    padding: 2px 10px;
    border: 1px solid palette(mid);
}
QProgressBar#busy { max-height: 3px; border: 0; background: transparent; }
QProgressBar#busy::chunk { background: palette(highlight); }
"""

CHIP_STYLE = """
QPushButton {
    border: 1px solid palette(mid);
    border-radius: 12px;
    padding: 3px 12px;
    background: palette(button);
}
QPushButton:hover { border-color: palette(highlight); }
QPushButton:checked { border: 2px solid palette(highlight); background: palette(alternate-base); font-weight: 600; }
QPushButton:disabled { color: palette(placeholder-text); }
"""

# state -> (dot colour, label); the tray icon's dot colours (traykit.icons.DOT_COLOURS:
# green, yellow, red, grey), one shade deeper so the dot also reads on light windows
STATES = {
    "ok": ("#26a269", ""),
    "warning": ("#e5a50a", ""),
    "error": ("#e01b24", ""),
    "off": ("#9a9996", ""),
}


def contrast(one, other):
    """WCAG contrast ratio of two colours."""
    def luminance(colour):
        red, green, blue = (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                            for value in (colour.redF(), colour.greenF(), colour.blueF()))
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue
    light, dark = sorted((luminance(one), luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def muted_colour(palette):
    """Colour of secondary text: the text's, as close to the window's as 4.5:1 allows."""
    text, window = palette.color(QPalette.ColorRole.WindowText), palette.color(QPalette.ColorRole.Window)
    for share in range(60, 100, 5):
        colour = QColor(*(round((a * share + b * (100 - share)) / 100) for a, b in
                          zip(text.getRgb()[:3], window.getRgb()[:3], strict=True)))
        if contrast(colour, window) >= 4.5:
            return colour.name()
    return text.name()


def section_label(text):
    label = QLabel(text)
    label.setObjectName("section")
    return label


def muted_label(text="", wrap=True):
    label = QLabel(text)
    label.setObjectName("muted")
    label.setTextFormat(Qt.TextFormat.PlainText)        # it may hold a name a phone chose
    label.setWordWrap(wrap)
    return label


class PanelWindow(QWidget):
    def __init__(self, title, icon_name, owner):
        super().__init__()
        self.owner = owner
        self.setObjectName("panel")
        self.setWindowTitle(title)
        self.setWindowIcon(QIcon.fromTheme(icon_name))
        self._restyle()
        self.setMinimumWidth(360)
        self.resize(500, 680)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.busy = QProgressBar()
        self.busy.setObjectName("busy")
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setVisible(False)
        outer.addWidget(self.busy)

        header = QHBoxLayout()
        header.setContentsMargins(18, 16, 18, 8)
        header.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(QIcon.fromTheme(icon_name).pixmap(40, 40))
        icon.setAccessibleName(title)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("title")
        self.subtitle = muted_label()
        names.addWidget(self.title)
        names.addWidget(self.subtitle)
        header.addLayout(names, 1)
        self.pill = QLabel()
        self.pill.setObjectName("pill")
        self.pill.setAccessibleDescription(_("Connection state"))
        header.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)

        scroll = self.scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(18, 4, 18, 12)
        self.body.setSpacing(10)
        self.host_note = self._note_frame("note")
        self.message = self._note_frame("message")
        self.body.addWidget(self.host_note)
        self.body.addWidget(self.message)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.footer = QHBoxLayout()
        self.footer.setContentsMargins(18, 8, 18, 14)
        self.footer.setSpacing(8)
        outer.addLayout(self.footer)

        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(lambda: self.message.setVisible(False))
        QShortcut(QKeySequence(QKeySequence.StandardKey.Close), self, activated=self.close)
        QShortcut(QKeySequence("Esc"), self, activated=self.close)

    # ------------------------------------------------------------ building blocks
    def _note_frame(self, name):
        frame = QFrame()
        frame.setObjectName(name)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label, 1)
        frame.label = label
        frame.setVisible(False)
        return frame

    def add_footer_button(self, text, callback, tooltip=""):
        button = QPushButton(text)
        button.setToolTip(tooltip)
        button.clicked.connect(callback)
        self.footer.addWidget(button)
        return button

    def add_footer_stretch(self):
        self.footer.addStretch(1)

    def add_session_option(self, text, checked, callback):
        """Check box at the end of the window body (keeps the footer short on narrow windows)."""
        self.session_box = QtWidgets.QCheckBox(text)
        self.session_box.setChecked(checked)
        self.session_box.toggled.connect(callback)
        self.body.addWidget(self.session_box)

    def show_autostart(self, enabled):
        self.session_box.blockSignals(True)
        self.session_box.setChecked(enabled)
        self.session_box.blockSignals(False)

    def _restyle(self):
        style = STYLE.replace("@muted", muted_colour(QApplication.palette()))
        if style != self.styleSheet():
            self.setStyleSheet(style)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange:
            self._restyle()

    # ------------------------------------------------------------ state
    def set_state(self, kind, text, subtitle=None):
        colour = STATES.get(kind, STATES["off"])[0]
        self.pill.setText(f"<span style='color:{colour}'>●</span> {html.escape(text)}")
        self.pill.setToolTip(text)
        self.pill.setAccessibleName(text)
        if subtitle is not None:
            self.subtitle.setText(subtitle)
            self.subtitle.setVisible(bool(subtitle))

    def set_host_note(self, text):
        self.host_note.label.setText(text)
        self.host_note.setVisible(bool(text))

    def show_message(self, text, error=False, timeout_ms=8000):
        self.message.setProperty("error", "true" if error else "false")
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.label.setText(text)
        self.message.setVisible(bool(text))
        if text and timeout_ms:
            self._message_timer.start(timeout_ms)

    def set_busy(self, busy):
        self.busy.setVisible(busy)

    # ------------------------------------------------------------ showing
    def present_near(self, tray_geometry=None):
        """Show, raise and focus (user-requested), next to the icon on X11 when known."""
        if QApplication.platformName() == "xcb" and tray_geometry is not None and tray_geometry.isValid() \
                and not self.isVisible():
            screen = QApplication.screenAt(tray_geometry.center()) or QApplication.primaryScreen()
            area = screen.availableGeometry()
            size = self.sizeHint().expandedTo(self.size())
            x = min(max(area.left(), tray_geometry.center().x() - size.width() // 2), area.right() - size.width())
            if tray_geometry.center().y() > area.center().y():
                y = max(area.top(), tray_geometry.top() - size.height() - 8)
            else:
                y = min(tray_geometry.bottom() + 8, area.bottom() - size.height())
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        # With a tray icon the window only hides; without one, closing quits
        # (nothing would be left to reach the app).
        if getattr(self.owner, "tray", None) is not None:
            event.ignore()
            self.hide()
        else:
            event.accept()
            self.owner.quit()


class FlowLayout(QtWidgets.QLayout):
    """Chips laid out left to right, wrapping to the next line when the width ends."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect, apply):
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line > 0:
                x, y, line = rect.x(), y + line + self._spacing, 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line = max(line, hint.height())
        return y + line - rect.y()


class Chips(QWidget):
    """One choice among a few, as chips that wrap; ``chosen(key)`` runs when the person picks one."""

    def __init__(self, chosen, choices=()):
        super().__init__()
        self.setStyleSheet(CHIP_STYLE)
        self.flow = FlowLayout(self)
        self.group = QButtonGroup(self)
        self.buttons = {}
        self._chosen, self._choices = chosen, []
        self.offer(choices)

    def offer(self, choices, current=None):
        """``choices``: [(key, label) or (key, label, icon)]. Equal ones keep their buttons, and with
        them the focus and a press under way."""
        if list(choices) != self._choices:
            self._choices = list(choices)
            for button in self.buttons.values():
                self.group.removeButton(button)
                self.flow.removeWidget(button)      # the layout must not hold a widget being destroyed
                button.deleteLater()
            self.buttons = {}
            for key, label, *icon in choices:
                button = self.buttons[key] = QPushButton(*icon, label)
                button.setCheckable(True)
                button.clicked.connect(lambda _checked=False, k=key: self._chosen(k))
                self.group.addButton(button)
                self.flow.addWidget(button)
        self.group.setExclusive(False)
        for key, button in self.buttons.items():
            button.setChecked(key == current)
        self.group.setExclusive(True)
