"""@brief The «IPC-7351» group of the footprint side panel: what a calculation would use, or exactly why there is none.

Item 25 (HANDOFF «PIANO VOCE 25»), interface only. The calculator
(`core.ipc7351.calculate`) needs the package's toleranced dimensions
(`PackageGeometry.terminal_dimensions`), its terminal form, a density level
and the IPC-7351 table values (`core.ipc7351_tables`). The repository's
tables are NOT transcribed (every value None until a human copies them from
a licensed copy of the standard), so today every calculation is refused --
and this module says so: how many values are missing for the user and, in
the audit's «Dettagli tecnici», only the names of the missing keys
(`missing_keys_line`), together with every other reason that would still
block it (dimensions or limits not declared, terminal form not declared,
pull-back unknown, inputs that describe no real package). The first key's
citation and the file to fill (`technical_details`) are for developers and
tests only: never shown nor written to the user's log, recorded at DEBUG
level of the `logging` module only (`log_technical_details`; review M8,
finding 4: the citation is a placeholder until transcribed, and a repository
path means nothing to the user of the installed program).

`ipc_status` is pure (no Qt); `IpcAuditDialog` shows its text read-only.
No calculation ever replaces pads from here: «Applica piazzole IPC» stays
disabled while anything blocks it, and the replacing step itself is not
built yet (its tooltip says so).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QPlainTextEdit, QVBoxLayout

from ..core.ipc7351 import (AXES, FORMULA_CHECKED_AGAINST_STANDARD, IpcInputRefused, IpcTableNotTranscribed,
                            ToleranceMissing, calculate)
from ..core.ipc7351_tables import LEAD_FORMS, LEVELS, REQUIRED_KEYS, real_tables

#: Project-file key of the chosen density level (absent: the default).
PROJECT_KEY = "ipc_density_level"

#: Density level used when the project chose none. The PROGRAM's default,
#: not a recommendation of the standard: the board's design decides.
DEFAULT_LEVEL = "B"

#: Labels of the density levels (Italian sources): IPC-7351 names A the
#: most land protrusion, B the nominal, C the least.
LEVEL_LABELS = (
    ("A", "A — massima (più rame attorno ai terminali)"),
    ("B", "B — nominale"),
    ("C", "C — minima (meno rame, per schede dense)"),
)

#: Labels of the terminal forms the calculator knows (Italian sources).
LEAD_FORM_LABELS = (
    ("gull_wing", "Ad ala di gabbiano"),
    ("j_lead", "A J"),
    ("chip", "Chip a due terminali"),
    ("flat_no_lead", "Senza piedini (QFN, DFN, SON)"),
)

#: `PackageGeometry.lead_form` words that ARE terminal forms of the
#: calculator; «unknown» declares none. The ONE map: the window reads a
#: package's declared form through `declared_lead_form`.
DECLARED_LEAD_FORMS = {"gull_wing": "gull_wing", "j_lead": "j_lead"}

#: `ipc_status(lead_form=...)` value of «Non dichiarata» chosen in «Calcolo…»:
#: the user asks for NO terminal form, whatever the package declares. None
#: means something else -- «use the package's own form» -- so choosing
#: «Non dichiarata» on a gull-wing package used gull-wing (review
#: 2026-11-21, S8-3).
LEAD_FORM_NOT_DECLARED = "not_declared"

#: Where the terminal form a status used came from (`IpcStatus.lead_form_source`).
LEAD_FORM_SOURCES = ("package", "chosen", "none")


def declared_lead_form(package) -> Optional[str]:
    """@brief The terminal form a package declares, as the calculator names it.

    @param package A `PackageGeometry`, or None.
    @return A key of `core.ipc7351_tables.LEAD_FORMS` from
        `DECLARED_LEAD_FORMS`, or None when the package declares none.
    """
    return DECLARED_LEAD_FORMS.get(getattr(package, "lead_form", None))


@dataclass
class IpcStatus:
    """@brief What the «IPC-7351» group says: the calculations made, or why none is possible.

    @note `missing_tables`, `total_tables`, `first_missing` and
        `first_citation` describe the repository's tables whatever the
        package: they block every calculation until transcribed.
    """
    #: Density level used.
    level: str
    #: Terminal form used, one of `core.ipc7351_tables.LEAD_FORMS`, or None when not declared.
    lead_form: Optional[str]
    #: [(axis, IpcCalculation)] of the calculations that went through.
    calculations: list = field(default_factory=list)
    #: Translated reasons that block a calculation, most fixable first.
    reasons: list = field(default_factory=list)
    #: Number of table entries without a value.
    missing_tables: int = 0
    #: Number of table entries the calculator needs (`REQUIRED_KEYS`).
    total_tables: int = 0
    #: Key of the first entry without a value, or "".
    first_missing: str = ""
    #: Where the first missing value is in the standard, or "".
    first_citation: str = ""
    #: Keys of every table entry without a value, in `REQUIRED_KEYS` order.
    missing_keys: list = field(default_factory=list)
    #: Where `lead_form` came from, one of `LEAD_FORM_SOURCES`: "package"
    #: (declared by the package, or chosen equal to it), "chosen" (chosen in
    #: «Calcolo…»), "none" (no form: none declared, or «Non dichiarata»
    #: chosen). The audit states it (`lead_form_line`).
    lead_form_source: str = "none"

    @property
    def possible(self) -> bool:
        """@brief Whether at least one calculation went through and nothing blocks.

        @return True only with calculations and no reason.
        """
        return bool(self.calculations) and not self.reasons


def _missing_tables(tables) -> tuple:
    """(count, first key, its citation text, every missing key) of the table entries without a value."""
    missing = [key for key in REQUIRED_KEYS if not tables.entry(key).transcribed]
    if not missing:
        return 0, "", "", []
    return len(missing), missing[0], tables.entry(missing[0]).citation.text(), missing


def ipc_status(package, level: str, tx: Callable[[str], str], *, lead_form: Optional[str] = None,
               tables=None) -> IpcStatus:
    """@brief Try the IPC-7351 calculation of a package and say what it gives or why it cannot.

    @param package `core.package_geometry.PackageGeometry`, or None.
    @param level Density level, one of `LEVELS` (anything else: the default).
    @param tx Translation function.
    @param lead_form Terminal form chosen in the audit dialog; None reads the
        package's declared `lead_form` (only «gull_wing» and «j_lead» are
        declared there; «unknown» declares none); `LEAD_FORM_NOT_DECLARED`
        uses NO form, whatever the package declares.
    @param tables `core.ipc7351_tables.Tables`; None for the repository's.
    @return The `IpcStatus`. Never raises for a refused calculation: every
        refusal becomes a reason, the untranscribed tables first.
    @note One calculation per pair of rows whose span is declared
        (`span_x`, `span_y`); with neither, the missing span is a reason.
        A dimension without its printed limits is never widened by an
        assumed tolerance (`core.tolerances.ToleranceMissing`).
    """
    tables = real_tables() if tables is None else tables
    level = level if level in LEVELS else DEFAULT_LEVEL
    declared = declared_lead_form(package)
    if lead_form is None:
        lead_form = declared
    lead_form = lead_form if lead_form in LEAD_FORMS else None
    source = "none" if lead_form is None else ("package" if lead_form == declared else "chosen")
    status = IpcStatus(level=level, lead_form=lead_form, total_tables=len(REQUIRED_KEYS), lead_form_source=source)
    count, first, citation, keys = _missing_tables(tables)
    status.missing_tables, status.first_missing, status.first_citation = count, first, citation
    status.missing_keys = keys
    if count:
        # For the end user: what is missing, never how a developer fills it
        # (review W5a, L7; M8, finding 4). The audit's «Dettagli tecnici»
        # names the missing keys only (`missing_keys_line`).
        status.reasons.append(tx("Valori della norma IPC-7351 non ancora disponibili in questa versione: "
                                 "{missing} su {total}.").format(missing=count, total=len(REQUIRED_KEYS)))
    if package is None:
        status.reasons.append(tx("Nessun package: il calcolo IPC-7351 vale per i footprint con i pad del package."))
        return status
    if lead_form is None:
        status.reasons.append(tx("Forma dei terminali non dichiarata: sceglila in «Calcolo…» (ala di gabbiano, "
                                 "a J, chip, senza piedini)."))
    dimensions = getattr(package, "terminal_dimensions", None)
    axes = [axis for axis in AXES if dimensions is not None and dimensions.get(f"span_{axis}") is not None]
    missing = []
    roles = [f"span_{axis}" for axis in axes] or ["span_x"]
    for role in roles + ["terminal_length", "terminal_width"]:
        try:
            if dimensions is None:
                raise ToleranceMissing(role, "absent")
            dimensions.limits(role)
        except ToleranceMissing as exc:
            missing.append(str(exc))
    # `ToleranceMissing` names the role and the missing limit in its own words.
    status.reasons.extend(missing)
    if lead_form is None or missing:
        return status
    seen = set(status.reasons)
    for axis in axes:
        try:
            status.calculations.append((axis, calculate(dimensions, lead_form, level, axis=axis, tables=tables)))
        except IpcTableNotTranscribed:
            # Already said once, with the count and the first citation.
            continue
        except (ToleranceMissing, IpcInputRefused, ValueError) as exc:
            reason = str(exc)
        else:
            continue
        if reason not in seen:
            seen.add(reason)
            status.reasons.append(reason)
    return status


def status_line(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief The one-line summary under the level selector.

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return Translated line: the untranscribed tables when they block (the
        reason every project shares), else the first other reason, else
        that a calculation is ready to be read.
    """
    if status.missing_tables:
        return tx("Livello {level}: nessun calcolo, valori della norma IPC-7351 non ancora disponibili in questa "
                  "versione: {missing} su {total}.").format(level=status.level, missing=status.missing_tables,
                                                           total=status.total_tables)
    if status.reasons:
        return tx("Livello {level}: calcolo non possibile. {reason}").format(level=status.level,
                                                                          reason=status.reasons[0])
    return tx("Livello {level}: calcolo possibile, apri «Calcolo…» per i passaggi.").format(level=status.level)


def apply_refusal(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief Why «Applica piazzole IPC» is disabled (always, today).

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return The first blocking reason; with none, that the replacing step is
        not built yet: no calculation replaces pads silently, and none does
        so at all until that step exists.
    """
    if status.reasons:
        return status.reasons[0]
    return tx("Il calcolo c'è, ma la sostituzione delle piazzole non è ancora disponibile: confronta i valori di "
              "«Calcolo…» con i pad e modificali a mano.")


def audit_text(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief Everything «Calcolo…» shows, as plain text.

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return First the terminal form used and where it came from
        (`lead_form_line`), then the audit lines of each calculation
        (inputs, table values with citations, intermediates, results), then
        the reasons that block,
        then the state of the formula's check against the standard, then --
        while table values are missing -- a «Dettagli tecnici» heading with
        `missing_keys_line`.
    @note CONTRACT CHANGED (review M8, finding 4): the heading held
        `technical_details` -- a placeholder citation («IPC-7351 ? §?») and
        a repository path. It now holds the missing key names only.
    """
    lines = [lead_form_line(status, tx), ""]
    for axis, calculation in status.calculations:
        lines.append(tx("Righe affacciate lungo l'asse {axis}:").format(axis=axis.upper()))
        lines.extend(f"  {line}" for line in calculation.audit_lines())
        lines.append("")
    if status.reasons:
        lines.append(tx("Il calcolo non è possibile:"))
        lines.extend(f"- {reason}" for reason in status.reasons)
        lines.append("")
    if not FORMULA_CHECKED_AGAINST_STANDARD:
        lines.append(tx("Le formule non sono ancora state confrontate parola per parola con la norma."))
        lines.append("")
    details = missing_keys_line(status, tx)
    if details:
        lines.append(tx("Dettagli tecnici"))
        lines.append(details)
    return "\n".join(lines).strip()


def lead_form_line(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief The audit's first line: which terminal form the calculation used, and whence.

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return One translated line naming the form (`LEAD_FORM_LABELS`) and
        whether the package declares it or it was chosen in «Calcolo…»;
        «nessuna» when no form was used.
    """
    labels = dict(LEAD_FORM_LABELS)
    if status.lead_form is None or status.lead_form not in labels:
        return tx("Forma dei terminali usata: nessuna.")
    form = tx(labels[status.lead_form])
    if status.lead_form_source == "package":
        return tx("Forma dei terminali usata: {form} (dichiarata dal package).").format(form=form)
    return tx("Forma dei terminali usata: {form} (scelta qui).").format(form=form)


def missing_keys_line(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief The «Dettagli tecnici» line of «Calcolo…»: the names of the missing table keys.

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return '' when no table value is missing; else one translated line
        listing every missing key (`core.ipc7351_tables` names, not
        translated). No citation and no file: see `technical_details`.
    """
    if not status.missing_keys:
        return ""
    return tx("Chiavi dei valori mancanti: {keys}.").format(keys=", ".join(status.missing_keys))


#: Where the IPC-7351 table values are transcribed, named by the technical details only.
TABLES_FILE = "kicadgen/core/ipc7351_tables.py"


def technical_details(status: IpcStatus, tx: Callable[[str], str]) -> str:
    """@brief The developer's view of the missing table values: first key, its citation, the file.

    @param status The `IpcStatus`.
    @param tx Translation function.
    @return '' when no table value is missing; else one translated sentence.
    @note CONTRACT CHANGED (review M8, finding 4): for developers and tests
        only. It was written to the user's log at every start and shown
        under «Dettagli tecnici»; the citation is a placeholder until the
        tables are transcribed and the path is a repository path, so the
        program shows neither and writes neither to the user's log; the
        same facts go to the DEBUG level of `logging`
        (`log_technical_details`). The user reads `missing_keys_line`.
    """
    if not status.missing_tables:
        return ""
    return tx("Primo valore mancante: {key} ({citation}). I valori vanno trascritti da una copia licenziata "
              "della norma in {path}, con la citazione completa.").format(
        key=status.first_missing, citation=status.first_citation, path=TABLES_FILE)


#: Diagnostic logger of the IPC-7351 group: DEBUG records only, never the user's log.
_LOG = logging.getLogger(__name__)


def log_technical_details(status: IpcStatus, seen: set) -> bool:
    """@brief Record the developer's view of the missing table values at DEBUG level, once per content.

    @param status The `IpcStatus`.
    @param seen Keys already recorded by this caller (the window keeps one
        set per session); updated in place.
    @return True when a record was emitted; False when no table value is
        missing or the same facts were already recorded.
    @note Coordinator decision on review M8, finding 4: the first missing
        key, its citation (a placeholder until transcribed) and the file to
        fill reach the `logging` module at DEBUG level only -- the
        program's diagnostic channel, silent unless a developer configures a
        handler -- never the user's log nor «Calcolo…». English and not
        translated: it is not a user-visible string.
    """
    if not status.missing_tables:
        return False
    key = (status.missing_tables, status.total_tables, status.first_missing, status.first_citation)
    if key in seen:
        return False
    seen.add(key)
    _LOG.debug("IPC-7351 tables: %d of %d values not transcribed; first missing %s (%s); transcribe them "
               "from a licensed copy of the standard in %s, with the full citation.",
               status.missing_tables, status.total_tables, status.first_missing, status.first_citation,
               TABLES_FILE)
    return True


class IpcAuditDialog(QDialog):
    """@brief «Calcolo…»: the read-only audit of the IPC-7351 calculation, or exactly why there is none.

    @note The terminal form can be chosen here when the package declares
        none (QFN, chips): the text is recomputed; nothing is stored and no
        pad is changed.
    """

    def __init__(self, parent, tx: Callable[[str], str], level: str, compute: Callable[[Optional[str]], IpcStatus],
                 declared_form: Optional[str]):
        """@brief Build the dialog.

        @param parent Parent widget.
        @param tx Translation function of the window.
        @param level Density level shown in the title.
        @param compute `lead_form -> IpcStatus`: called with
            `LEAD_FORM_NOT_DECLARED` for «Non dichiarata» (no form, whatever
            the package declares) or a form key; never with None.
        @param declared_form The package's declared terminal form, or None.
        """
        super().__init__(parent)
        self._tx = tx
        self._compute = compute
        self.setWindowTitle(tx("Calcolo IPC-7351 · livello {level}").format(level=level))
        column = QVBoxLayout(self)
        form = QFormLayout()
        column.addLayout(form)
        self.lead_form = QComboBox(self)
        # Its own value, never None (which `ipc_status` reads as «the package's form»).
        self.lead_form.addItem(tx("Non dichiarata"), LEAD_FORM_NOT_DECLARED)
        for key, label in LEAD_FORM_LABELS:
            text = tx(label)
            if key == declared_form:
                text = tx("{form} (dichiarata dal package)").format(form=text)
            self.lead_form.addItem(text, key)
        self.lead_form.setCurrentIndex(max(0, self.lead_form.findData(declared_form or LEAD_FORM_NOT_DECLARED)))
        form.addRow(tx("Forma dei terminali:"), self.lead_form)
        self.text = QPlainTextEdit(self)
        self.text.setReadOnly(True)
        self.text.setProperty("i18n_skip", True)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text.setMinimumSize(560, 320)
        column.addWidget(self.text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        self.lead_form.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self, *_args) -> None:
        """Recompute with the chosen terminal form and show the text."""
        self.text.setPlainText(audit_text(self._compute(self.lead_form.currentData()), self._tx))

    def shown_text(self) -> str:
        """@brief The text the dialog shows.

        @return Plain text.
        """
        return self.text.toPlainText()
