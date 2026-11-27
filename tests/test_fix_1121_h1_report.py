"""@brief Re-review of 2026-11-21 (fixer H1): the verification report and the folder-bound workers.

1. R7-G5 -- a pad of the delivered file takes an applied pad's provenance only
   when it is the same copper: shape, layers, rounding, drill offset, and a
   rotation equal modulo the copper's symmetry (a centred oval turned 180
   degrees is the same, a rectangle turned 90 degrees is not);
2. R1-F4 -- the STEP and WRL models are stamped on the window's thread and
   read by the worker, which refuses a model rewritten meanwhile;
3. R1-F3 -- the report gate is asked again after the save dialog and the
   overwrite question, right before the files are read;
4. R1-F7 -- a package project's report pads carry the provenance of the
   applied pads when the file holds them (the K7-1 window test used a pin
   header, whose pads carry none);
5. R1-F8 -- a rename waits for the step-1 component check.

Each rule has a positive and a negative case told apart by structure. No AI,
no network, no kicad-cli.
"""
import os
import re
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from kicadgen.core.footprint import Pad  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.services import verification_report as vr  # noqa: E402
from tests.test_edit_menu_window import fp  # noqa: E402,F401


# ── R7-G5: the full copper identity ─────────────────────────────────────────

def _file(pad_text: str) -> str:
    """A one-pad footprint text."""
    return f'(footprint "X" (layer "F.Cu")\n  {pad_text}\n)\n'


def _built(**values) -> Pad:
    """A built through-hole pad 1 (oval 2 x 1.5 mm, 0.9 mm hole, «*.Cu» «*.Mask») with a provenance word."""
    fields = dict(number="1", pad_type="thru_hole", shape="oval", at=(0.0, 0.0), size=(2.0, 1.5),
                  layers=("*.Cu", "*.Mask"), drill=0.9, sources={"pad_size": "read"})
    fields.update(values)
    return Pad(**fields)


def _matched(pad_text: str, built: Pad) -> bool:
    """True when the file's single pad took the built pad's provenance."""
    pads = vr.pads_from_footprint_text(_file(pad_text), [built])
    return pads[0].sources is not None


def test_a_rect_does_not_take_the_provenance_of_an_oval_of_the_same_size():
    """The reviewer's probe: shape was not compared."""
    assert not _matched('(pad "1" thru_hole rect (at 0 0) (size 2 1.5) (drill 0.9) (layers "*.Cu" "*.Mask"))',
                        _built())
    # Negative: the same oval does.
    assert _matched('(pad "1" thru_hole oval (at 0 0) (size 2 1.5) (drill 0.9) (layers "*.Mask" "*.Cu"))',
                    _built())


@pytest.mark.parametrize("shape, size, turn, same", [
    ("oval", (2.0, 1.5), 180, True),       # point-symmetric: turned 180 degrees it is the same copper
    ("oval", (2.0, 1.5), 90, False),       # a quarter turn is other copper
    ("rect", (1.7, 1.7), 90, True),        # a square: every quarter turn
    ("rect", (1.7, 1.7), 45, False),
    ("circle", (1.7, 1.7), 37, True),      # a disc with a round hole: any turn
])
def test_the_rotation_is_compared_modulo_the_coppers_symmetry(shape, size, turn, same):
    built = _built(shape=shape, size=size)
    text = (f'(pad "1" thru_hole {shape} (at 0 0 {turn}) (size {size[0]} {size[1]}) (drill 0.9) '
            '(layers "*.Cu" "*.Mask"))')
    assert _matched(text, built) is same


def test_an_oval_drill_breaks_the_discs_symmetry():
    """A disc with a slot is symmetric at 180 degrees only: the slot turns with the pad."""
    built = _built(shape="circle", size=(2.0, 2.0), drill=None, drill_slot=(1.2, 0.6))
    turned = '(pad "1" thru_hole circle (at 0 0 {}) (size 2 2) (drill oval 1.2 0.6) (layers "*.Cu" "*.Mask"))'
    assert _matched(turned.format(180), built)
    assert not _matched(turned.format(90), built)


def test_layers_rounding_and_offset_are_part_of_the_copper():
    built = _built(pad_type="smd", shape="roundrect", size=(1.2, 0.6), layers=("F.Cu", "F.Paste", "F.Mask"),
                   drill=None, roundrect_rratio=0.25)
    same = '(pad "1" smd roundrect (at 0 0) (size 1.2 0.6) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))'
    assert _matched(same, built)
    assert not _matched(same.replace("0.25", "0.1"), built), "another rounding"
    assert not _matched(same.replace(' "F.Paste"', ""), built), "no paste: other layers"
    offset = '(pad "1" thru_hole oval (at 0 0) (size 2 1.5) (drill 0.9 (offset 0.2 0)) (layers "*.Cu" "*.Mask"))'
    assert not _matched(offset, _built()), "copper off its hole"
    # An offset copper turned 180 degrees is elsewhere: no symmetry is granted.
    assert vr._rotation_period(vr.pads_from_footprint_text(_file(offset))[0]) == 360.0


# ── R1-F4: models stamped on the GUI thread, read by the worker ────────────

def _files(tmp_path):
    files = vr.expected_component_files(tmp_path, "X")
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    files["step"].write_bytes(b"ISO-10303-21; step")
    files["wrl"].write_bytes(b"#VRML V2.0 utf8")
    return files


def test_an_unchanged_model_is_read_by_the_worker(tmp_path):
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    assert set(stamps) == {"step", "wrl"}
    assert vr.read_deferred_files(files, stamps) == {"step": b"ISO-10303-21; step", "wrl": b"#VRML V2.0 utf8"}


def _replaced_alike(path) -> None:
    """Replace `path` by a staged file of the SAME size and the SAME modification time (a publication within one clock tick)."""
    info = os.stat(path)
    staged = path.with_name(path.name + ".partial")
    staged.write_bytes(bytes(reversed(path.read_bytes())))
    os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(staged, path)
    after = os.stat(path)
    assert (after.st_size, after.st_mtime_ns) == (info.st_size, info.st_mtime_ns), "size and time alike"


def test_a_model_rewritten_after_the_stamp_is_refused(tmp_path):
    """CONTRACT CHANGED (review of the third round, 2026-11-21, M3-L2): the rewrite kept the size and the time.

    The first case wrote another size, so the size alone refused it; a
    staged file of the same size and modification time put in place is
    refused by its file ID and ctime.
    """
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    _replaced_alike(files["step"])
    with pytest.raises(vr.ComponentFileChanged) as raised:
        vr.read_deferred_files(files, stamps)
    assert raised.value.path == files["step"]
    # Same size, other time: refused as well.
    stamps = vr.stat_component_files(files)
    info = os.stat(files["wrl"])
    os.utime(files["wrl"], ns=(info.st_atime_ns, info.st_mtime_ns + 10_000_000))
    with pytest.raises(vr.ComponentFileChanged):
        vr.read_deferred_files(files, stamps)


def test_a_model_absent_when_stamped_stays_absent(tmp_path):
    """Negative: nothing to refuse; a model that appears later is not taken (the report describes the stamp)."""
    files = _files(tmp_path)
    files["wrl"].unlink()
    stamps = vr.stat_component_files(files)
    assert stamps["wrl"] is None
    files["wrl"].write_bytes(b"#VRML later")
    assert vr.read_deferred_files(files, stamps)["wrl"] is None


def _worker_outcome(qapp, monkeypatch, files, stamps, change=None):
    """Run the report worker synchronously with its kicad-cli and writing steps faked; return (outcome, bytes built)."""
    built = {}
    monkeypatch.setattr(vr, "detect_tool_versions", lambda **_kw: None)
    monkeypatch.setattr(vr, "export_svg_images", lambda *_a, **_kw: vr.ImageExport({}, ()))
    monkeypatch.setattr(vr, "build_report", lambda **kw: built.update(kw.get("file_bytes") or {}) or "report")
    monkeypatch.setattr(vr, "write_report_files",
                        lambda *_a, **_kw: vr.ReportWriteOutcome(written=(), pdf_error="", stale=()))
    worker = gui._VerificationReportWorker({"files": files, "file_bytes": {"footprint": b"fp"},
                                            "deferred_stamps": stamps}, {})
    seen = []
    worker.done.connect(lambda outcome, _token: seen.append(outcome))
    if change:
        change()
    try:
        worker.run()
    finally:
        worker._release()
    return seen[0], built


def test_the_worker_hashes_the_models_it_read(qapp, monkeypatch, tmp_path):
    files = _files(tmp_path)
    outcome, built = _worker_outcome(qapp, monkeypatch, files, vr.stat_component_files(files))
    assert outcome.kind == "ok", outcome
    assert built == {"footprint": b"fp", "step": b"ISO-10303-21; step", "wrl": b"#VRML V2.0 utf8"}


def test_the_worker_fails_on_a_model_rewritten_meanwhile(qapp, monkeypatch, tmp_path):
    """CONTRACT CHANGED (review of the third round, 2026-11-21, M3-L2): the model is replaced alike (same size and time)."""
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    outcome, built = _worker_outcome(qapp, monkeypatch, files, stamps,
                                     change=lambda: _replaced_alike(files["step"]))
    assert outcome.kind == "failed" and not outcome.write_error
    assert str(files["step"]) in outcome.error and "cambiato" in outcome.error
    assert built == {}, "nothing was built from the changed model"


def test_the_window_reads_only_the_symbol_and_the_footprint(fp, monkeypatch):
    read = []
    real = vr.read_component_files
    monkeypatch.setattr(vr, "read_component_files", lambda files, roles=None: read.append(roles) or real(files, roles))
    inputs = fp._verification_report_inputs()
    assert read and set(read[0]) == {"symbol", "footprint"}
    assert set(inputs["deferred_stamps"]) == {"step", "wrl"}
    assert not {"step", "wrl"} & set(inputs["file_bytes"])


# ── R1-F3: the gate asked again after the modals ────────────────────────────

class _Worker:
    """Stand-in for `_VerificationReportWorker` that records being started."""
    started = []

    def __init__(self, inputs, targets, **_kw):
        self.done = type("Signal", (), {"connect": lambda _self, _slot: None})()
        # The phase signal of the real worker (2026-11-27), connected by the window.
        self.step = type("Signal", (), {"connect": lambda _self, _slot: None})()

    def start(self):
        _Worker.started.append(self)

    def isRunning(self):  # noqa: N802 - Qt name
        return False


def _export(window, monkeypatch, tmp_path, blocks):
    """Run «Rapporto di verifica…» with the gate answering `blocks` in turn; return the messages shown."""
    answers = iter(blocks)
    _Worker.started = []
    monkeypatch.setattr(window, "_verification_report_block", lambda: next(answers, blocks[-1]))
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda _default: str(tmp_path / "r.html"))
    monkeypatch.setattr(window, "_verification_report_inputs", lambda: {})
    monkeypatch.setattr(gui, "_VerificationReportWorker", _Worker)
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    window._export_verification_report()
    window._report_worker = None
    return told


def test_a_gate_closed_during_the_save_dialog_refuses_the_report(fp, monkeypatch, tmp_path):
    told = _export(fp, monkeypatch, tmp_path, ["", fp.REPORT_WAIT_CHECK])
    assert told == [fp.i18n.text(fp.REPORT_WAIT_CHECK)] and _Worker.started == []


def test_a_gate_still_open_after_the_save_dialog_starts_the_report(fp, monkeypatch, tmp_path):
    told = _export(fp, monkeypatch, tmp_path, ["", ""])
    assert told == [] and len(_Worker.started) == 1


# ── R1-F7: a package project's pads carry their provenance ─────────────────

def _write_footprint(window, edit=None):
    """Write the footprint the applied parameters build into the project, `edit` applied to its text."""
    _params, host = window._footprint_inputs_now()
    text = window._build_footprint(host).render()
    if edit:
        text = edit(text)
    files = vr.expected_component_files(window._project_dir(), window._component_name())
    files["footprint"].parent.mkdir(parents=True, exist_ok=True)
    files["footprint"].write_text(text, encoding="utf-8")


def _package_with_sources(window):
    """The `fp` package with a provenance word on every pad."""
    window._rebind_package_pins([replace(pin, sources={"pad_size": "read"}) for pin in window.package_geometry.pins])


def test_a_package_file_pad_carries_the_applied_pads_provenance(fp):
    _package_with_sources(fp)
    _write_footprint(fp)
    pads = fp._verification_report_inputs()["pads"]
    assert pads and all(pad.sources == {"pad_size": "read"} for pad in pads)


def test_a_package_file_pad_moved_by_hand_has_none(fp):
    """Negative: the file's pad 1 is 0.5 mm away from the applied pad 1: no provenance for it, the others keep theirs."""
    _package_with_sources(fp)
    _write_footprint(fp, lambda text: re.sub(r'(\(pad "1"\s+smd\s+\w+\s+\(at\s+)(-?[\d.]+)',
                                             lambda match: match.group(1) + str(float(match.group(2)) + 0.5),
                                             text, count=1))
    pads = {pad.number: pad for pad in fp._verification_report_inputs()["pads"]}
    assert pads["1"].sources is None
    assert all(pad.sources == {"pad_size": "read"} for number, pad in pads.items() if number != "1")


# ── R1-F8: a rename waits for the component check ───────────────────────────

def test_a_rename_waits_for_the_component_check(fp, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(fp.kicad_check_panel, "is_running", lambda: True)
    assert fp._project_folder_workers_running()
    old = fp._component_name()
    assert fp._apply_project_rename(old + "_RN") == old


def test_no_check_running_lets_a_rename_through(fp, monkeypatch):
    """Negative: the same window, no check running: the folder-bound workers are idle."""
    monkeypatch.setattr(fp.kicad_check_panel, "is_running", lambda: False)
    assert not fp._project_folder_workers_running()
