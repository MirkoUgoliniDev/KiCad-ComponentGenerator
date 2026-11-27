"""@brief Warning or error mark beside a field, and the window it opens.

@details User request (2026-11-27): a coloured border alone does not say that
a field has something to read, and the reason was written far from it, in the
list of the checks. Wherever a field has a problem a mark stands BESIDE it —
a yellow triangle for a warning, a red octagon for an error (two shapes, so
the pair is told apart without colour) — and a click opens a modal window with
every finding of that field, how to fix each one and, only where a finding
declares a fix whose value is certain, a button that applies it.

One component for every field of the program (text, number, list): the mark
is a sibling widget of the editor, never drawn inside it, so a spin box's
arrows or a line edit's own action are not covered.

The module knows nothing about the rules: the owner hands it `FieldFinding`
values already translated and receives back the one whose fix was asked.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                             QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget)

from . import theme
from .finding_details import SEVERITY_TITLES

#: Icon file, in `gui/assets`, of each severity.
MARK_ICONS = {"error": "finding-error.svg", "warning": "finding-warning.svg"}

#: Side of the mark's icon, in logical pixels: the size of the help icon of
#: the same rows minus its ring, so the two read as one family.
MARK_ICON_SIDE = 20

#: Width of the findings window, in logical pixels: about 70 characters of
#: text per line, the length a paragraph is still read comfortably at.
DIALOG_WIDTH = 520

#: Largest share of the screen's available height the findings window
#: takes; beyond it the findings scroll and the buttons stay in view.
DIALOG_SCREEN_SHARE = 0.8

#: Text colour of the severity heading in the window, by severity.
SEVERITY_COLOURS = {"error": theme.RED, "warning": theme.YELLOW}


@dataclass(frozen=True)
class FieldFinding:
    """@brief One problem of a field, ready to be shown.

    @param severity `error` or `warning` (anything else reads as a warning).
    @param message Translated text of the problem.
    @param hint Translated remedy, '' when there is none.
    @param fix_text Translated sentence saying what the fix button will do
        (e.g. which value it writes); '' when the finding has no certain fix,
        and then no button is offered.
    @param fix Opaque token of the owner (e.g. the rule's finding) handed
        back when the user asks for the fix; ignored without `fix_text`.
    """
    severity: str
    message: str
    hint: str = ""
    fix_text: str = ""
    fix: object = None

    @property
    def fixable(self) -> bool:
        """@brief Whether the finding offers a fix button.

        @return True when `fix_text` is not empty.
        """
        return bool(self.fix_text)


def worst_severity(findings) -> str:
    """@brief The severity a field shows for its findings.

    @param findings Iterable of `FieldFinding`.
    @return 'error' when any is an error, 'warning' when there are only
        others, '' for no finding.
    """
    severities = [finding.severity for finding in findings]
    if not severities:
        return ""
    return "error" if "error" in severities else "warning"


class FieldFindingMark(QToolButton):
    """@brief The clickable mark beside a field: hidden without findings.

    @note A real button on purpose: it takes the keyboard focus (the owner
        puts it right after its field in the Tab order), opens with Space,
        Enter or Return, and a screen reader announces «Avviso: <field>»
        (warning) or «Errore: <field>» (error).
    """

    def __init__(self, translate, reserve: bool = True, parent: QWidget | None = None) -> None:
        """@brief Build the mark, hidden.

        @param translate Callable mapping an Italian source text to the
            interface language.
        @param reserve True to keep the mark's place while it is hidden: the
            findings of a field change at every key typed, and a field that
            grew and shrank each time would be worse than the empty place.
            False where the findings change rarely and a permanent gap would
            separate the field from the text that follows it.
        @param parent Optional Qt parent.
        """
        super().__init__(parent)
        self._translate = translate
        self._title = ""
        self._findings: tuple = ()
        self._suppressed = False
        self.setObjectName("fieldFindingMark")
        self.setAutoRaise(True)
        self.setIconSize(QSize(MARK_ICON_SIDE, MARK_ICON_SIDE))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Reached with Tab, so the focus must be seen on it, as on the field
        # it follows. On the widget, not in the application style sheet: the
        # theme gives no tool button a style of its own by name
        # (tests/test_3d_tab_workflow_icons.py keeps the icon bars uniform).
        self.setStyleSheet(f"QToolButton:focus {{ border: 1px solid {theme.BLUE}; }}")
        # Composed, already translated texts: the generic retranslation pass
        # would take them for catalogue keys.
        self.setProperty("i18n_skip", True)
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(reserve)
        self.setSizePolicy(policy)
        self.setVisible(False)

    def findings(self) -> tuple:
        """@brief The findings shown now.

        @return Tuple of `FieldFinding`, empty when the mark is hidden.
        """
        return self._findings

    def severity(self) -> str:
        """@brief The severity shown now.

        @return 'error', 'warning' or '' (hidden).
        """
        return worst_severity(self._findings)

    def title(self) -> str:
        """@brief The name of the field the mark stands beside.

        @return The translated name given to `set_findings`, '' before it.
        """
        return self._title

    def set_suppressed(self, suppressed: bool) -> None:
        """@brief Hide the mark while its field is not in use, whatever its findings.

        @param suppressed True while the field beside it is disabled because
            its value is not used: a mark there would tell the user to
            write in a field that cannot be edited. The findings are kept
            and shown again when the field comes back.
        """
        self._suppressed = bool(suppressed)
        self.setVisible(bool(self.severity()) and not self._suppressed)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        """@brief Open with Enter and Return too, not only with Space.

        @param event The key event.
        @note Qt presses a tool button with Space only; a user who reaches
            the mark with Tab expects Enter to open it as well.
        """
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_findings(self, title: str, findings) -> None:
        """@brief Show the mark of the worst finding, or hide it when there is none.

        @param title Translated name of the field, for the tooltip, the
            accessible name and the window's heading.
        @param findings Iterable of `FieldFinding`; empty hides the mark.
        """
        self._title = str(title or "")
        self._findings = tuple(findings or ())
        severity = self.severity()
        self.setProperty("severity", severity)
        if not severity:
            self.setVisible(False)
            self.setToolTip("")
            self.setAccessibleName("")
            self.setAccessibleDescription("")
            return
        self.setIcon(_mark_icon(severity))
        word = self._translate(SEVERITY_TITLES[severity][1])
        name = f"{word}: {self._title}" if self._title else word
        lines = [name] + [finding.message for finding in self._findings]
        lines.append(self._translate("Clic per la spiegazione e il rimedio."))
        self.setToolTip("\n\n".join(lines))
        self.setAccessibleName(name)
        self.setAccessibleDescription(" ".join(finding.message for finding in self._findings))
        self.setVisible(not self._suppressed)


def _mark_icon(severity: str) -> QIcon:
    """The icon of a severity from `gui/assets` (the warning one for an unknown value)."""
    asset = MARK_ICONS.get(severity, MARK_ICONS["warning"])
    return QIcon(str(Path(__file__).parent / "assets" / asset))


def build_field_findings_dialog(parent: QWidget | None, title: str, findings, translate) -> QDialog | None:
    """@brief Build (not show) the modal window of the findings of one field.

    @param parent Owner window; the dialog is centred on it.
    @param title Translated name of the field, the window's heading.
    @param findings Iterable of `FieldFinding`, shown in the given order.
    @param translate Callable mapping an Italian source text to the
        interface language.
    @return The dialog, or None when there is no finding to show. After
        `exec()` its `chosen_fix` attribute holds the `FieldFinding` whose fix
        button was pressed, or None when the window was only closed.
    @note A fix button exists only for a finding with `fix_text`, and that
        sentence stands next to it: the user reads what will be written
        before pressing. The window opens to EXPLAIN: «Chiudi» (close) is
        the default button and has the focus, so Enter or Return only
        close it and a fix is applied by pressing its own button, never by
        dismissing the window (review 2026-11-27, L1). A lone fix button
        keeps the accent style, which marks it as the suggested action.
    @note The findings scroll inside the window when they are taller than
        `DIALOG_SCREEN_SHARE` of the screen: the heading and the buttons
        always stay in view (review 2026-11-27, L2).
    """
    findings = [finding for finding in (findings or ()) if finding.message]
    if not findings:
        return None
    dialog = QDialog(parent)
    dialog.setObjectName("fieldFindings")
    dialog.setWindowTitle(translate("Dettagli del controllo"))
    dialog.setModal(True)
    dialog.setMinimumWidth(DIALOG_WIDTH)
    # The texts are already translated: the window's i18n pass must not read
    # them back as catalogue sources.
    dialog.setProperty("i18n_skip", True)
    dialog.chosen_fix = None
    column = QVBoxLayout(dialog)
    column.setSpacing(8)
    if title:
        heading = QLabel(title)
        heading.setObjectName("fieldFindingsField")
        font = heading.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.15)
        heading.setFont(font)
        heading.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(heading)
    fixable = [finding for finding in findings if finding.fixable]
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    close = buttons.button(QDialogButtonBox.StandardButton.Close)
    close.setText(translate("Chiudi"))
    body = QWidget()
    body.setObjectName("fieldFindingsBody")
    blocks = QVBoxLayout(body)
    blocks.setContentsMargins(0, 0, 0, 0)
    blocks.setSpacing(8)
    for index, finding in enumerate(findings):
        if index:
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setObjectName("fieldFindingSeparator")
            blocks.addWidget(line)
        blocks.addLayout(_finding_block(dialog, finding, translate, sole_fix=len(fixable) == 1))
    blocks.addStretch(1)
    scroll = QScrollArea()
    scroll.setObjectName("fieldFindingsScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    # The window's own background shows through: no second panel colour.
    scroll.setStyleSheet("#fieldFindingsScroll, #fieldFindingsBody { background: transparent; }")
    scroll.setWidget(body)
    column.addWidget(scroll, 1)
    buttons.rejected.connect(dialog.reject)
    column.addWidget(buttons)
    close.setDefault(True)
    close.setFocus(Qt.FocusReason.OtherFocusReason)
    # Wrapped labels need less height once they have the window's width: Qt
    # sizes a new dialog from their narrow size hint and would leave it tall
    # and half empty. The findings get the height they need at this width,
    # up to the cap; beyond it they scroll.
    margins = column.contentsMargins()
    inner = DIALOG_WIDTH - margins.left() - margins.right()
    needed = blocks.totalHeightForWidth(inner)
    # Height of everything but the findings (heading, buttons, margins): the
    # layout's minimum less the share the still empty scroll area has in it.
    chrome = column.totalMinimumSize().height() - scroll.minimumSizeHint().height()
    limit = int(_available_height(parent) * DIALOG_SCREEN_SHARE)
    if chrome + needed > limit:
        # The scroll bar takes width from the texts: measure them again.
        bar = scroll.verticalScrollBar().sizeHint().width()
        needed = blocks.totalHeightForWidth(max(1, inner - bar))
    scroll.setMinimumHeight(max(0, min(needed, limit - chrome)))
    dialog.resize(DIALOG_WIDTH, min(chrome + needed, limit))
    return dialog


def _available_height(parent: QWidget | None) -> int:
    """Height, in logical pixels, of the usable area of the screen the window opens on."""
    screen = parent.screen() if parent is not None else None
    if screen is None:
        screen = QApplication.primaryScreen()
    # Without any screen (never in a running program) nothing is capped.
    return screen.availableGeometry().height() if screen is not None else 100000


def _finding_block(dialog: QDialog, finding: FieldFinding, translate, sole_fix: bool) -> QVBoxLayout:
    """The severity, the text, the remedy and the optional fix row of one finding."""
    block = QVBoxLayout()
    block.setSpacing(4)
    severity = finding.severity if finding.severity in SEVERITY_TITLES else "warning"
    mark, word = SEVERITY_TITLES[severity]
    head = QLabel(f"{mark} {translate(word)}")
    head.setObjectName("findingSeverity")
    head.setProperty("severity", severity)
    font = head.font()
    font.setBold(True)
    head.setFont(font)
    head.setStyleSheet(f"color: {SEVERITY_COLOURS[severity]};")
    block.addWidget(head)
    block.addWidget(_selectable(finding.message, "findingMessage"))
    if finding.hint:
        remedy = QLabel(translate("Come correggere:"))
        remedy.setObjectName("findingRemedyTitle")
        remedy_font = remedy.font()
        remedy_font.setBold(True)
        remedy.setFont(remedy_font)
        block.addSpacing(4)
        block.addWidget(remedy)
        block.addWidget(_selectable(finding.hint, "findingRemedy"))
    if finding.fixable:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(_selectable(finding.fix_text, "findingFixText"), 1)
        button = QPushButton(translate("Correggi"))
        button.setObjectName("primary" if sole_fix else "findingFix")
        button.setProperty("finding_fix", True)
        # Never the default: Enter closes the window, it does not fix.
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False, chosen=finding: _choose_fix(dialog, chosen))
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        block.addSpacing(6)
        block.addLayout(row)
    return block


def _choose_fix(dialog: QDialog, finding: FieldFinding) -> None:
    """Remember the finding whose fix was asked and close the window as accepted."""
    dialog.chosen_fix = finding
    dialog.accept()


def _selectable(text: str, name: str) -> QLabel:
    """A wrapped plain-text label whose text the mouse and the keyboard can select."""
    label = QLabel(text)
    label.setObjectName(name)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                  | Qt.TextInteractionFlag.TextSelectableByKeyboard)
    return label


def show_field_findings(parent: QWidget | None, title: str, findings, translate) -> FieldFinding | None:
    """@brief Open the window of a field's findings and wait for it to close.

    @param parent Owner window; the dialog is centred on it.
    @param title Translated name of the field.
    @param findings Iterable of `FieldFinding`.
    @param translate Callable mapping an Italian source text to the
        interface language.
    @return The finding whose fix the user asked for, or None (window only
        closed, or nothing to show).
    @note The dialog is released after `exec()` (tests rule: a dialog kept
        alive can crash a later test through the garbage collector).
    """
    dialog = build_field_findings_dialog(parent, title, findings, translate)
    if dialog is None:
        return None
    try:
        dialog.exec()
        return dialog.chosen_fix
    finally:
        dialog.deleteLater()
