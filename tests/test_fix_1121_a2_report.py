"""@brief Verification report fixes of the 2026-11-21 review (fixer A2): K7-1, K7-5, GA-1, GA-4.

Each rule has a positive and a negative case told apart by structure:

- K7-1: the report is refused while the files on disk are not the ones the
  parameters build (the KiCad gate), and its pads, hash and drawings come
  from ONE read of the files: a pad of the file takes the provenance of the
  applied pad at the same place only, a pad the parameters do not build has
  none; bytes given to the builder are hashed instead of the disk.
- K7-5: the three files replace the older ones as one set: a replace that
  fails puts every older file back and leaves no new one; a PDF that cannot
  be made leaves the older PDF, named as stale.
- GA-1: a rename waits for the running report; a dropped outcome clears the
  «in preparazione» line.
- GA-4: the report's body is the APPLIED one, not an unapplied draft's.

No AI, no network, no kicad-cli: the check is scripted and the report's
kicad-cli steps are replaced on the service module.
"""
import hashlib
import threading
from pathlib import Path

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from kicadgen.core.footprint import Pad  # noqa: E402
from kicadgen.services import verification_report  # noqa: E402
from tests.test_kicad_guided_tab import (FILE_READ, OK, READ, Script, enter_kicad_tab, finished,  # noqa: E402
                                         guided, wait_idle, wait_until)
from tests.test_tab_title_marks import _settle  # noqa: E402
from tests.test_window_wiring_1119 import _fake_kicad_steps, _wait_report  # noqa: E402


FOOTPRINT_TEXT = """(footprint "X" (layer "F.Cu")
  (pad "1" smd rect (at -1 0) (size 1.2 0.6) (layers "F.Cu"))
  (pad "2" thru_hole circle (at 1 0 90) (size 1.6 1.6) (drill 0.8) (layers "*.Cu"))
  (pad "3" thru_hole oval (at 3 0) (size 2 1.4) (drill oval 1.2 0.6) (layers "*.Cu"))
)
"""


def _applied(number, at, size, pad_type="smd", shape="rect", rotation=0.0, drill=None, slot=None, word="read"):
    """A built pad with a provenance word on its size.

    CONTRACT CHANGED (re-review of 2026-11-21, R7-G5): the layers are part of
    the copper identity now, so a through-hole pad is built on «*.Cu» as the
    file writes it (it was built on «F.Cu» and still matched).
    """
    layers = ("*.Cu",) if pad_type == "thru_hole" else ("F.Cu",)
    return Pad(number=number, pad_type=pad_type, shape=shape, at=at, size=size, layers=layers, rotation=rotation,
               drill=drill, drill_slot=slot, sources={"pad_size": word})


# ── K7-1, service: pads from the hashed bytes ────────────────────────────

def test_a_file_pad_takes_the_provenance_of_the_applied_pad_at_the_same_place_only():
    applied = [_applied("1", (-1.0, 0.0), (1.2, 0.6), word="read"),
               _applied("2", (1.0, 0.0), (1.6, 1.6), "thru_hole", "circle", 90.0, drill=0.8, word="estimated"),
               # Negative: same number, moved by 0.5 mm -> not the file's pad 3.
               _applied("3", (3.5, 0.0), (2.0, 1.4), "thru_hole", "oval", slot=(1.2, 0.6), word="read")]
    pads = verification_report.pads_from_footprint_text(FOOTPRINT_TEXT.encode("utf-8"), applied)
    assert [pad.number for pad in pads] == ["1", "2", "3"]
    assert pads[0].sources == {"pad_size": "read"} and pads[1].sources == {"pad_size": "estimated"}
    assert pads[1].drill == 0.8 and pads[1].rotation == 90.0
    assert pads[2].drill_slot == (1.2, 0.6) and pads[2].sources is None, "no applied pad there: no provenance"
    entry = verification_report._pad_entry(pads[2])
    assert set(entry["to_verify"]) >= {"position", "size", "shape", "drill"}


def test_a_text_without_a_footprint_gives_no_pads():
    assert verification_report.pads_from_footprint_text("(kicad_symbol_lib)") is None
    assert verification_report.pads_from_footprint_text(b"\xff\xfe not utf-8") is None


def test_given_bytes_are_hashed_instead_of_the_file_read_again(tmp_path):
    files = verification_report.expected_component_files(tmp_path, "X")
    files["footprint"].parent.mkdir()
    files["footprint"].write_bytes(b"old footprint")
    contents = verification_report.read_component_files(files)
    assert contents["footprint"] == b"old footprint" and contents["symbol"] is None
    files["footprint"].write_bytes(b"rewritten after the read")
    with_bytes = verification_report.build_report(name="X", project_dir=tmp_path, files=files,
                                                  file_bytes=contents, report_date="2026-11-21")
    entry = next(item for item in with_bytes.files if item["role"] == "footprint")
    assert entry["sha256"] == hashlib.sha256(b"old footprint").hexdigest()
    # Negative: without bytes the builder reads the disk, as before.
    from_disk = verification_report.build_report(name="X", project_dir=tmp_path, files=files,
                                                 report_date="2026-11-21")
    entry = next(item for item in from_disk.files if item["role"] == "footprint")
    assert entry["sha256"] == hashlib.sha256(b"rewritten after the read").hexdigest()


def test_the_drawings_are_made_from_the_given_bytes(tmp_path):
    files = verification_report.expected_component_files(tmp_path, "X")
    files["footprint"].parent.mkdir()
    files["footprint"].write_bytes(b"disk")
    exported = []

    def run(command, timeout=None, cwd=None):
        """Record what kicad-cli would have read and write one SVG."""
        source = Path(command[-1])
        mod = next(source.glob("*.kicad_mod")) if source.is_dir() else source
        exported.append(mod.read_bytes())
        out = Path(command[command.index("-o") + 1])
        (out / "X.svg").write_text("<svg/>", encoding="utf-8")
        return type("Done", (), {"returncode": 0})()
    verification_report.export_svg_images(files, "X", cli="kicad-cli", run=run,
                                          file_bytes={"footprint": b"read once", "symbol": None})
    assert exported == [b"read once"], "the footprint from the bytes; a symbol missing when read is not drawn"
    exported.clear()
    verification_report.export_svg_images(files, "X", cli="kicad-cli", run=run)
    assert exported == [b"disk"], "negative: without bytes the disk file is copied"


# ── K7-5, service: the three files as one set ────────────────────────────

def _report():
    return verification_report.build_report(name="X", project_dir=".", files={}, report_date="2026-11-21")


def _targets(folder):
    return {extension: folder / f"X-verifica.{extension}" for extension in ("json", "html", "pdf")}


def _fake_pdf(report, path, **_options):
    Path(path).write_bytes(b"%PDF new")


def test_a_failed_replace_puts_every_older_file_back(tmp_path):
    targets = _targets(tmp_path)
    for extension, path in targets.items():
        path.write_bytes(f"old {extension}".encode())
    from kicadgen.fsutil import replace_file

    def refuse_html(source, target):
        """The new HTML cannot be moved in (the folder refuses it at that moment); the restore succeeds."""
        if Path(target) == targets["html"] and Path(source).name.startswith(".report-"):
            raise PermissionError(13, "held by another program", str(target))
        replace_file(source, target)
    with pytest.raises(OSError):
        verification_report.write_report_files(_report(), targets, pdf_writer=_fake_pdf, replace=refuse_html)
    assert {path.suffix: path.read_bytes() for path in targets.values()} == {
        ".json": b"old json", ".html": b"old html", ".pdf": b"old pdf"}, "the older set, unchanged"
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(path.name for path in targets.values()), \
        "no temporary or moved-aside file left"
    # Negative: the same folder, nothing refused -> the new set in place.
    outcome = verification_report.write_report_files(_report(), targets, pdf_writer=_fake_pdf)
    assert outcome.written == (targets["json"], targets["html"], targets["pdf"]) and outcome.stale == ()
    assert targets["pdf"].read_bytes() == b"%PDF new" and b"old" not in targets["json"].read_bytes()


def test_a_rollback_that_fails_names_where_the_older_file_is(tmp_path):
    """The HTML target refuses every move onto it, the restore too: the older HTML is never deleted,
    and the error names the file it waits in. Negative: the other older files are back in place."""
    targets = _targets(tmp_path)
    for extension, path in targets.items():
        path.write_bytes(f"old {extension}".encode())
    from kicadgen.fsutil import replace_file

    def refuse_html(source, target):
        if Path(target) == targets["html"]:
            raise PermissionError(13, "held by another program", str(target))
        replace_file(source, target)
    with pytest.raises(OSError) as raised:
        verification_report.write_report_files(_report(), targets, pdf_writer=_fake_pdf, replace=refuse_html)
    kept = [path for path in tmp_path.iterdir() if path.name.startswith(".X-verifica.html")]
    assert len(kept) == 1 and kept[0].read_bytes() == b"old html" and str(kept[0]) in str(raised.value)
    assert targets["json"].read_bytes() == b"old json" and targets["pdf"].read_bytes() == b"old pdf"


def test_a_pdf_that_cannot_be_made_leaves_the_older_one_named_as_stale(tmp_path):
    targets = _targets(tmp_path)
    targets["pdf"].write_bytes(b"old pdf")

    def no_pdf(report, path, **_options):
        raise RuntimeError("no QGuiApplication")
    outcome = verification_report.write_report_files(_report(), targets, pdf_writer=no_pdf)
    assert outcome.written == (targets["json"], targets["html"]) and outcome.pdf_error == "no QGuiApplication"
    assert outcome.stale == (targets["pdf"],) and targets["pdf"].read_bytes() == b"old pdf"
    # Negative: no older PDF -> nothing stale to name.
    targets["pdf"].unlink()
    outcome = verification_report.write_report_files(_report(), targets, pdf_writer=no_pdf)
    assert outcome.stale == () and not targets["pdf"].exists()


# ── K7-1 / GA-4, window ─────────────────────────────────────────────────

def _checked(window, monkeypatch):
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)


def test_the_report_is_refused_for_files_behind_the_parameters(guided, monkeypatch):
    window = guided
    _checked(window, monkeypatch)
    name = window._component_name()
    footprint = window._project_dir() / f"{name}.pretty" / f"{name}.kicad_mod"
    file_pads = footprint.read_text(encoding="utf-8").count("(pad ")
    # Negative first: a finished check of the files the parameters build.
    assert window._verification_report_block() == ""
    window.field_cols.setValue(window.field_cols.value() + 1)
    _settle(window)
    block = window._verification_report_block()
    assert block and block == window._kicad_block_now()[1], "the KiCad gate's reason, with its remedy"
    window._refresh_verification_report_action()
    assert not window.btn_verification_report.isEnabled()
    inputs = window._verification_report_inputs()
    assert len(inputs["pads"]) == file_pads, "the pads of the hashed file, not of the parameters"
    assert inputs["checks"] is None, "the old check rows are not reported"


def test_the_report_body_is_the_applied_one(guided, monkeypatch):
    window = guided
    _checked(window, monkeypatch)
    real = verification_report.body_from_package
    seen = []
    monkeypatch.setattr(verification_report, "body_from_package",
                        lambda geometry, sources=None: seen.append(window._fp_applied_swap_active
                                                                   if window.has_pending_footprint_edits()
                                                                   else "no draft") or real(geometry, sources))
    window._verification_report_inputs()
    assert seen == ["no draft"]
    # Positive: with a pending draft the body is read inside the applied swap.
    monkeypatch.setattr(window, "has_pending_footprint_edits", lambda: True)
    monkeypatch.setattr(window, "_fp_applied", {"drawings": [], "texts": {}, "pad_overrides": {},
                                                "package_pins": None, "anchor": (0.0, 0.0)}, raising=False)
    seen.clear()
    window._verification_report_inputs()
    assert seen == [True]


# ── GA-1 / K7-5, window ─────────────────────────────────────────────────

def test_a_rename_waits_for_the_running_report(guided, monkeypatch):
    window = guided
    _checked(window, monkeypatch)
    hold = threading.Event()
    _fake_kicad_steps(monkeypatch, hold)
    target = window._project_dir() / "r.html"
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda default: str(target))
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    window.btn_verification_report.click()
    assert window._report_running()
    old = window._component_name()
    assert window._apply_project_rename(old + "_RN") == old, "refused while the report runs"
    assert told and window._project_dir().name == old
    hold.set()
    _wait_report(window)
    assert (window._project_dir() / "r.json").is_file(), "the report reached its folder"
    # Negative: no report running -> the rename goes through.
    assert window._apply_project_rename(old + "_RN") == old + "_RN"


def test_a_dropped_outcome_clears_the_preparation_line(guided):
    window = guided
    window._set_report_status("Rapporto di verifica in preparazione…")
    window._report_serial = 7
    outcome = type("Outcome", (), {"kind": "ok", "paths": (), "pdf_error": "", "stale": ()})()
    window._on_verification_report_done(outcome, (7, window._project_dir() / "elsewhere"))
    assert window.label_report_status.text() == "" and window._report_status_source is None
    # Negative: an outcome of the open project is shown.
    window._report_serial = 8
    window._on_verification_report_done(outcome, (8, window._project_dir()))
    assert "salvato" in window.label_report_status.text()


def test_an_older_pdf_left_in_place_is_said(guided, monkeypatch):
    window = guided
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
    stale = window._project_dir() / "X-verifica.pdf"
    outcome = type("Outcome", (), {"kind": "ok", "paths": (), "pdf_error": "no Qt", "stale": (stale,)})()
    window._report_serial = 3
    window._on_verification_report_done(outcome, (3, window._project_dir()))
    assert len(warned) == 1 and str(stale) in warned[0] and "precedente" in warned[0]
    # Negative: no older PDF -> the plain «PDF not created» message, no stale path.
    warned.clear()
    outcome.stale = ()
    window._report_serial = 4
    window._on_verification_report_done(outcome, (4, window._project_dir()))
    assert len(warned) == 1 and str(stale) not in warned[0]


def test_a_rename_waits_for_a_library_search(guided, monkeypatch):
    """GA-1, the «Scegli…» search: it reads the old folder's token; the rename waits for it."""
    window = guided
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    old = window._component_name()
    window._suggestions_worker = object()        # a search in flight
    try:
        assert window._apply_project_rename(old + "_RN") == old
    finally:
        window._suggestions_worker = None
    # Negative: no search -> the rename goes through.
    assert window._apply_project_rename(old + "_RN") == old + "_RN"
