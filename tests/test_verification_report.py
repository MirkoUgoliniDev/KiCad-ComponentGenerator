"""@brief Tests of the exportable component verification report (kicadgen/services/verification_report.py).

Each rule gets a positive and a negative case that differ structurally:
an estimated pad against a read one, a missing KiCad against a kicad-cli that
draws, a path inside the project against one outside it. No KiCad, FreeCAD,
network or AI call is used: kicad-cli and the finders are faked.
"""
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from kicadgen.core.footprint import Pad
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from kicadgen.services import verification_report as vr
from kicadgen.services.component_check import Check
from kicadgen.services.project_costs import ProjectCosts


NAME = "PART1"


def _project(tmp_path):
    """@brief A project folder inside a fake home folder, with symbol, footprint and one document.

    @param tmp_path The test's temporary folder.
    @return (home, project, files) with `files` as `expected_component_files` gives them.
    """
    home = tmp_path / "home" / "someone"
    project = home / "Projects" / NAME
    files = vr.expected_component_files(project, NAME)
    files["footprint"].parent.mkdir(parents=True, exist_ok=True)
    files["symbol"].write_text("(kicad_symbol_lib)\n", encoding="utf-8")
    files["footprint"].write_text('(footprint "PART1")\n', encoding="utf-8")
    docs = project / "documents"
    docs.mkdir(exist_ok=True)
    (docs / "datasheet.pdf").write_bytes(b"%PDF-1.4 fake")
    return home, project, files


def _pads():
    """@brief Three THT pads: values estimated, values read, no provenance declared.

    @return The pads, in footprint order.
    """
    layers = ["*.Cu", "*.Mask"]
    return [
        Pad("1", "thru_hole", "circle", (0.0, 0.0), (1.6, 1.6), layers, drill=0.8,
            sources={"drill_mm": "estimated", "pad_size": "derived", "shape": "read"},
            lead={"shape": "round", "diameter_mm": 0.5}),
        Pad("2", "thru_hole", "circle", (2.54, 0.0), (1.6, 1.6), layers, drill=0.8,
            sources={"drill_mm": "read", "pad_size": "read", "shape": "read"}),
        Pad("3", "thru_hole", "circle", (5.08, 0.0), (1.6, 1.6), layers, drill=0.8),
    ]


def _build(tmp_path, **overrides):
    """@brief A report of the fake project with every section filled; `overrides` replace arguments.

    @param tmp_path The test's temporary folder.
    @param overrides Keyword arguments of `build_report` to replace.
    @return (report, home, project, files).
    """
    home, project, files = _project(tmp_path)
    arguments = dict(
        name=NAME, project_dir=project, files=files,
        checks=[Check("OK", "Lettura footprint in KiCad", "Letto."),
                Check("WARN", "Pad stimati", "Pad 1: foro stimato.", remedy="Verifica sul disegno.",
                      code="estimated_pads", pins=("1",))],
        pads=_pads(),
        body=vr.BodyInput(10.0, 5.0, 3.2, {"length": "read", "width": "read", "height": "estimated"}),
        documents=[vr.DocumentInput(project / "documents" / "datasheet.pdf", ("datasheet",))],
        tools=vr.ToolVersions("1.0.10", "10.0.6", "1.1"),
        ai_costs=ProjectCosts(run=2, run_started="2026-11-18T10:00:00+00:00",
                              run_by_model={"openai/model-a": (0.125, 3, 0)},
                              run_cached_by_model={"openai/model-a": 4, "deepseek/model-b": 2}),
        step_models={"pad_positions_prompt": "openai/model-a", "system_prompt_single": ""},
        default_model="openai/model-a",
        images=vr.ImageExport({}, (vr.ReportNote(vr.NOTE_KICAD_MISSING),)),
        report_date="2026-11-19", home=home)
    arguments.update(overrides)
    return vr.build_report(**arguments), home, project, files


# ── Provenance: estimated flagged, read not ─────────────────────────────


def test_estimated_pad_values_are_flagged_and_read_ones_are_not(tmp_path):
    """@brief Positive: pad 1's estimated hole, derived size and undeclared terminal are to verify.
    Negative: pad 2's read size, shape and hole are not (only its position, which no pad records).

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    pads = {pad["number"]: pad for pad in report.pads}
    assert pads["1"]["to_verify"] == ["position", "size", "drill", "lead"]
    assert pads["1"]["provenance"]["drill"] == "estimated"
    assert pads["2"]["to_verify"] == ["position"]
    assert pads["2"]["provenance"] == {"position": None, "size": "read", "shape": "read",
                                       "drill": "read", "lead": None}
    page = vr.to_html(report)
    rows = {row.split("</td>")[0].split("<td>")[-1]: row for row in page.split("<tr>") if "thru_hole" in row}
    assert "⚠" in rows["1"] and "stimato" in rows["1"]
    assert "⚠" not in rows["2"] and "letto" in rows["2"]


def test_undeclared_provenance_is_never_shown_as_read(tmp_path):
    """@brief Pad 3 carries no `sources`: «non dichiarato», neither «letto» nor flagged as an estimate
    in the page; in the JSON every value it has is in ``to_verify`` (L3: an empty list must not read
    as «all read»), the terminal it does not have is not.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    pad = [pad for pad in report.pads if pad["number"] == "3"][0]
    assert set(pad["provenance"].values()) == {None}
    assert pad["to_verify"] == ["position", "size", "shape", "drill"]
    assert pad["lead"] is None
    row = [row for row in vr.to_html(report).split("<tr>") if row.startswith("<td>3</td>")][0]
    assert "non dichiarato" in row and "letto" not in row and "⚠" not in row


def test_pinspec_pads_are_read_like_footprint_pads(tmp_path):
    """@brief A `PinSpec` gives the same fields as a `Pad`: name, slot hole, provenance.

    @param tmp_path The test's temporary folder.
    """
    pin = PinSpec("A1", 1.0, -2.0, 2.0, 1.2, name="VCC", pad_type="thru_hole", shape="oval",
                  drill_mm=1.0, drill_length_mm=0.6, sources={"drill_mm": "read", "pad_size": "estimated"})
    report, *_ = _build(tmp_path, pads=[pin])
    entry = report.pads[0]
    assert (entry["number"], entry["name"], entry["drill_mm"]) == ("A1", "VCC", [1.0, 0.6])
    assert entry["to_verify"] == ["position", "size", "shape"]


def test_body_provenance_from_the_package_and_value_sources():
    """@brief Positive: an estimated height is to verify. Negative: read length and width are not.

    The words come from `ExtractedParams.value_sources`; no geometry or no
    dimension gives no body at all.
    """
    package = PackageGeometry(name="P", body_length_mm=10.0, body_width_mm=5.0, body_height_mm=3.2)
    body = vr.body_from_package(package, {"body_length_mm": "read", "body_width_mm": "read",
                                          "body_height_mm": "estimated"})
    entry = vr._body_entry(body)
    assert entry["to_verify"] == ["height"]
    assert entry["provenance"]["length"] == "read"
    assert vr.body_from_package(None) is None
    assert vr.body_from_package(PackageGeometry(name="P")) is None


# ── KiCad missing: report still produced, with a note ───────────────────


def test_missing_kicad_gives_a_report_with_a_note_and_no_drawing(tmp_path):
    """@brief Positive: no kicad-cli -> no drawing, one «KiCad non trovato» note, report and HTML built.

    @param tmp_path The test's temporary folder.
    """
    _home, _project_dir, files = _project(tmp_path)
    export = vr.export_svg_images(files, NAME, cli_finder=lambda: None,
                                  run=lambda *a, **k: pytest.fail("kicad-cli must not run"))
    assert export.images == {}
    assert [note.code for note in export.notes] == [vr.NOTE_KICAD_MISSING]
    report, *_ = _build(tmp_path / "again", images=export)
    assert report.images == ()
    page = vr.to_html(report)
    assert "KiCad non trovato" in page and "<img" not in page


def test_finder_failure_counts_as_kicad_missing(tmp_path):
    """@brief A finder that raises is «KiCad not found», never an exception out of the report.

    @param tmp_path The test's temporary folder.
    """
    _home, _project_dir, files = _project(tmp_path)

    def broken():
        raise OSError("registry unreadable")

    export = vr.export_svg_images(files, NAME, cli_finder=broken)
    assert [note.code for note in export.notes] == [vr.NOTE_KICAD_MISSING]


def _fake_cli(svg_for, returncode=0):
    """@brief A fake `run` writing one SVG per export into the ``-o`` folder.

    @param svg_for Callable taking the scratch output folder, returning the SVG text.
    @param returncode Exit code of every fake run.
    @return (run, calls) with `calls` the commands received.
    """
    calls = []

    def run(command, *, timeout, cwd):
        calls.append(command)
        output = Path(command[command.index("-o") + 1])
        if returncode == 0:
            (output / f"{NAME}.svg").write_text(svg_for(output), encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode, "", "")
    return run, calls


def test_kicad_drawings_are_embedded_without_metadata_or_scratch_paths(tmp_path):
    """@brief Negative of the missing-KiCad case: a kicad-cli that draws gives both images, cleaned.

    @param tmp_path The test's temporary folder.
    """
    home, project, files = _project(tmp_path)
    run, calls = _fake_cli(lambda output: (
        f'<svg xmlns="http://www.w3.org/2000/svg"><title>SVG created as {output} 2026/11/19</title>'
        f'<desc>{home}</desc><text>{output}/x</text></svg>'))
    export = vr.export_svg_images(files, NAME, cli="kicad-cli.exe", run=run)
    assert set(export.images) == {"symbol", "footprint"} and export.notes == ()
    assert calls[0][1:3] == ["sym", "export"] and calls[1][1:3] == ["fp", "export"]
    for svg in export.images.values():
        assert "<title" not in svg and "<desc" not in svg and str(tmp_path) not in svg
    report = vr.build_report(name=NAME, project_dir=project, files=files, images=export,
                             report_date="2026-11-19", home=home)
    assert [image["kind"] for image in report.images] == ["symbol", "footprint"]
    assert "data:image/svg+xml;base64," in vr.to_html(report)


def test_a_failed_export_is_a_note_not_an_exception(tmp_path):
    """@brief kicad-cli refusing the input (exit 3) -> one note per drawing, no image.

    @param tmp_path The test's temporary folder.
    """
    _home, _project_dir, files = _project(tmp_path)
    run, _calls = _fake_cli(lambda output: "", returncode=3)
    export = vr.export_svg_images(files, NAME, cli="kicad-cli.exe", run=run)
    assert export.images == {}
    assert [(note.code, dict(note.values)["kind"]) for note in export.notes] == [
        (vr.NOTE_IMAGE_FAILED, "symbol"), (vr.NOTE_IMAGE_FAILED, "footprint")]


# ── Paths: inside the project relative, outside refused ─────────────────


def test_paths_are_relative_to_the_project(tmp_path):
    """@brief Positive: files and documents inside the project are written relative, POSIX spelling.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    paths = {entry["role"]: entry["path"] for entry in report.files}
    assert paths == {"symbol": "PART1.kicad_sym", "footprint": "PART1.pretty/PART1.kicad_mod",
                     "step": "PART1.3dshapes/PART1.step", "wrl": "PART1.3dshapes/PART1.wrl"}
    assert report.documents[0]["path"] == "documents/datasheet.pdf"


@pytest.mark.parametrize("outside", ["absolute", "dotdot"])
def test_a_path_outside_the_project_is_refused(tmp_path, outside):
    """@brief Negative: a file outside the project folder, absolute or through «..», is refused.

    @param tmp_path The test's temporary folder.
    @param outside How the path leaves the folder.
    """
    home, project, files = _project(tmp_path)
    stray = tmp_path / "elsewhere.kicad_mod"
    stray.write_text("x", encoding="utf-8")
    files["footprint"] = stray if outside == "absolute" else Path("..") / ".." / ".." / ".." / stray.name
    with pytest.raises(vr.ReportPathError):
        vr.build_report(name=NAME, project_dir=project, files=files, home=home)
    with pytest.raises(vr.ReportPathError):
        vr.build_report(name=NAME, project_dir=project, files={},
                        documents=[vr.DocumentInput(stray)], home=home)


def test_no_absolute_folder_reaches_the_report(tmp_path):
    """@brief Check texts naming the project or home folder are scrubbed in JSON and HTML.

    @param tmp_path The test's temporary folder.
    """
    home, project, files = _project(tmp_path)
    checks = [Check("SKIP", "Lettura", f"File mancante: {project / 'PART1.pretty'}",
                    remedy=f"Apri {home / 'Downloads'}")]
    report = vr.build_report(name=NAME, project_dir=project, files=files, checks=checks,
                             report_date="2026-11-19", home=home)
    text = vr.to_json(report) + vr.to_html(report)
    assert str(tmp_path) not in text and tmp_path.as_posix() not in text
    assert report.checks[0]["detail"].endswith("PART1.pretty")
    assert report.checks[0]["remedy"].startswith("Apri ~")


def _scrubbed(tmp_path, *texts, monkeypatch=None, short=None):
    """@brief The check details of a report whose checks carry `texts`, as the report keeps them.

    @param tmp_path The test's temporary folder.
    @param texts One check detail each.
    @param monkeypatch pytest's monkeypatch, needed with `short`.
    @param short {folder text: 8.3 spelling} faked for `_short_spelling`, or None.
    @return (details, home, project).
    """
    home, project, files = _project(tmp_path)
    if short is not None:
        monkeypatch.setattr(vr, "_short_spelling", lambda folder: short.get(str(folder)))
    report = vr.build_report(name=NAME, project_dir=project, files=files, home=home,
                             checks=[Check("OK", "t", text) for text in texts], report_date="2026-11-19")
    return [entry["detail"] for entry in report.checks], home, project


def test_an_absolute_path_outside_project_and_home_is_cut_to_its_last_component(tmp_path):
    """@brief Positive (M4): a drive path, one with spaces, a UNC share and a POSIX path outside the
    project and home folders keep only «<percorso esterno>» and their last component; the words
    after the path stay. Negative: a URL, «mm/s», a relative path and «~» are left as written."""
    texts = [r"Libreria globale aggiornata: D:\Clienti\AcmeCorp\Librerie\KiCadGen.pretty",
             r"Copiata in D:\Clienti\Acme Corp\Lib\KiCadGen.pretty (sovrascritta).",
             r"Condivisa \\server01\progetti\AcmeCorp\x.kicad_mod",
             "Vedi /home/other/AcmeCorp/lib.pretty adesso",
             "Fonte https://example.com/AcmeDocs/a.pdf a 5 mm/s",
             "Relativo PART1.pretty/PART1.kicad_mod e ~/Downloads"]
    details, *_ = _scrubbed(tmp_path, *texts)
    joined = "\n".join(details)
    assert "AcmeCorp" not in joined and "Acme Corp" not in joined and "server01" not in joined
    assert details[0] == r"Libreria globale aggiornata: <percorso esterno>\KiCadGen.pretty"
    assert details[1] == r"Copiata in <percorso esterno>\KiCadGen.pretty (sovrascritta)."
    assert details[2] == r"Condivisa <percorso esterno>\x.kicad_mod"
    assert details[3] == "Vedi <percorso esterno>/lib.pretty adesso"
    assert details[4:] == texts[4:]


def test_a_folder_is_replaced_only_where_its_name_ends(tmp_path):
    """@brief Negative (M4): the project «…/PART1» does not eat the start of its sibling «…/PART12»
    (which is still inside the home folder, so it becomes «~/Projects/PART12/…»), the home
    «…/someone» not the start of «…/someone.old» or of «…/someone 2/…»: those are outside paths and
    are cut. Positive: the folder followed by a separator, the end, a full stop or a space is
    replaced -- by «.» before a separator (a relative path follows), by «<progetto>» when the
    project folder is named alone, so «Salvato in <project>.» does not read «Salvato in ..», the
    parent folder."""
    import os
    sep = os.sep
    home, project, _files = _project(tmp_path)
    texts = [f"{project}2{sep}other.kicad_mod",
             f"{home}.old{sep}x",
             f"{home} 2{sep}y.txt",
             f"{project}{sep}PART1.pretty",
             f"Salvato in {project}.",
             f"Apri {home} adesso"]
    details, *_ = _scrubbed(tmp_path, *texts)
    assert details[0] == f"~{sep}Projects{sep}PART12{sep}other.kicad_mod"
    assert details[1] == f"<percorso esterno>{sep}x"
    assert details[2] == f"<percorso esterno>{sep}y.txt"
    assert details[3] == f".{sep}PART1.pretty"
    assert details[4] == "Salvato in <progetto>."
    assert details[5] == "Apri ~ adesso"
    assert "someone" not in "\n".join(details) and str(tmp_path) not in "\n".join(details)


def test_paths_with_doubled_separators_are_scrubbed(tmp_path):
    """@brief Positive (M1): a path whose separators a repr or JSON doubled -- ``str()`` of a
    PermissionError, a JSON-dumped path, a UNC share in a repr -- is scrubbed like its single
    spelling: the project folder to «.», the home folder to «~», an outside path to «<percorso
    esterno>» plus its last component; no component of the user's or the customer's folders
    survives. Negative: the doubled separator after the «.» left by the project scrubber is not
    taken for a UNC share (the relative path stays), and the name-end rule still keeps the
    sibling «PART12» out of the project."""
    import os
    double = "\\" * 2
    home, project, _files = _project(tmp_path)
    outside = r"D:\Clienti\Acme Corp\Relay\x.step"
    unc = r"\\server01\progetti\AcmeCorp\x.kicad_mod"
    texts = [str(PermissionError(13, "Permission denied", str(project / "PART1.step"))),
             str(PermissionError(13, "Permission denied", outside)),
             "Dati " + json.dumps({"path": str(home / "Downloads" / "x.pdf")}),
             "Dati " + json.dumps({"path": outside}),
             str(OSError(2, "No such file", unc)),
             "Copia " + str(project).replace(os.sep, double) + "2" + double + "y.txt"]
    details, *_ = _scrubbed(tmp_path, *texts)
    joined = "\n".join(details)
    assert str(tmp_path) not in joined and "someone" not in joined
    assert "Clienti" not in joined and "Acme" not in joined and "server01" not in joined
    separator = (double if os.sep == "\\" else "/")
    assert details[0] == f"[Errno 13] Permission denied: '.{separator}PART1.step'"
    assert details[1] == "[Errno 13] Permission denied: '<percorso esterno>\\x.step'"
    assert details[2] == 'Dati {"path": "~' + separator + "Downloads" + separator + 'x.pdf"}'
    assert details[3] == 'Dati {"path": "<percorso esterno>\\x.step"}'
    assert details[4] == "[Errno 2] No such file: '<percorso esterno>\\x.kicad_mod'"
    assert details[5] == "Copia ~" + double + "Projects" + double + "PART12" + double + "y.txt"


def test_doubled_separators_in_the_folder_scrubbers_and_single_ones_agree(tmp_path):
    """@brief Positive (M1): every spelling of one folder -- single backslashes, slashes, doubled
    backslashes, doubled slashes, mixed runs -- is the same folder for the scrubbers. Negative: a
    folder whose name only starts like the project («PART1X») is never taken for it in any
    spelling."""
    home = tmp_path / "h"
    project = home / "P"
    scrubbers = vr._scrubbers(project, home, "<progetto>")
    parts = [part for part in str(project).replace("\\", "/").split("/") if part]
    lead = "/" if str(project).startswith("/") else ""
    for run in ("\\", "/", "\\\\", "//", "\\/"):
        spelt = lead.replace("/", run) + run.join(parts)
        assert vr._scrub(spelt + run + "a.txt", scrubbers) == "." + run + "a.txt"
        assert vr._scrub("in " + spelt + ".", scrubbers) == "in <progetto>."
        assert vr._scrub(spelt + "X" + run + "a.txt", scrubbers) == "~" + run + "PX" + run + "a.txt"


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows paths are case-insensitive")
def test_folders_are_matched_case_insensitively_on_windows(tmp_path):
    """@brief Positive (M4): the project folder spelt in upper case is still the project.
    Negative: a sibling that only shares its prefix is not the project (it is under the home)."""
    _home, project, _files = _project(tmp_path)
    details, *_ = _scrubbed(tmp_path, f"{str(project).upper()}\\X.kicad_mod", f"{str(project).upper()}X\\y")
    assert details[0] == ".\\X.kicad_mod"
    assert details[1] == "~\\PROJECTS\\PART1X\\y"


def test_the_short_spelling_of_project_and_home_is_scrubbed(tmp_path, monkeypatch):
    """@brief Positive (M4): the 8.3 spellings of the project and of the home folder (faked here)
    become «.» and «~». Negative: the short spelling of an unrelated folder is an outside path."""
    home, project, _files = _project(tmp_path)
    short = {str(project): r"C:\PROJEC~1\PART1", str(home): r"C:\Users\SOMEON~1"}
    details, *_ = _scrubbed(tmp_path, r"C:\PROJEC~1\PART1\PART1.pretty", r"C:\Users\SOMEON~1\AppData\x",
                            r"C:\Users\OTHERU~1\y", monkeypatch=monkeypatch, short=short)
    assert details[0] == ".\\PART1.pretty"
    assert details[1] == "~\\AppData\\x"
    assert details[2] == "<percorso esterno>\\y"


@pytest.mark.skipif(__import__("os").name != "nt", reason="8.3 names exist only on Windows")
def test_real_short_spelling_of_a_long_folder(tmp_path):
    """@brief Positive (M4), real Windows call: a folder with a long name has an 8.3 spelling that the
    report replaces. Skipped when the volume has 8.3 names disabled."""
    project = tmp_path / "Long Project Folder Name"
    project.mkdir()
    short = vr._short_spelling(project)
    if not short or short.casefold() == str(project).casefold():
        pytest.skip("8.3 names disabled on this volume")
    assert vr._short_spelling(tmp_path / "missing folder") is None
    report = vr.build_report(name=NAME, project_dir=project, files={}, home=tmp_path / "nohome",
                             checks=[Check("OK", "t", f"{short}\\a.kicad_mod")], report_date="2026-11-19")
    assert report.checks[0]["detail"] == ".\\a.kicad_mod"


def test_an_outside_path_inside_a_drawing_keeps_the_svg_well_formed(tmp_path):
    """@brief Positive (M4): an outside path in an SVG text is cut with an XML-escaped stand-in, so the
    drawing still parses. Negative: the SVG namespace URL is untouched."""
    import xml.etree.ElementTree as ElementTree
    home, project, files = _project(tmp_path)
    svg = (r'<svg xmlns="http://www.w3.org/2000/svg"><text>D:\Clienti\AcmeCorp\x.kicad_mod</text></svg>')
    report = vr.build_report(name=NAME, project_dir=project, files=files, home=home, report_date="2026-11-19",
                             images=vr.ImageExport({"footprint": svg}))
    cleaned = report.images[0]["svg"]
    assert "AcmeCorp" not in cleaned and 'xmlns="http://www.w3.org/2000/svg"' in cleaned
    assert ElementTree.fromstring(cleaned).find("{http://www.w3.org/2000/svg}text").text == \
        "<percorso esterno>\\x.kicad_mod"


def test_the_project_label_inside_a_drawing_keeps_the_svg_well_formed(tmp_path):
    """@brief Positive (M1): the project folder named alone in an SVG text becomes the XML-escaped
    «<progetto>», so the drawing still parses. Negative: the project folder before a separator
    becomes the plain «.», which needs no escaping."""
    import xml.etree.ElementTree as ElementTree
    home, project, files = _project(tmp_path)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg"><text>{project}</text>'
           f'<text>{project / "x.kicad_mod"}</text></svg>')
    report = vr.build_report(name=NAME, project_dir=project, files=files, home=home, report_date="2026-11-19",
                             images=vr.ImageExport({"footprint": svg}))
    texts = [element.text for element in ElementTree.fromstring(report.images[0]["svg"]).iter(
        "{http://www.w3.org/2000/svg}text")]
    assert texts == ["<progetto>", "." + __import__("os").sep + "x.kicad_mod"]


def test_a_body_dimension_without_provenance_is_to_verify():
    """@brief Positive (L3): a body length given without a provenance word is to verify. Negative: a
    read width is not, and an absent height has nothing to verify."""
    entry = vr._body_entry(vr.BodyInput(10.0, 5.0, None, {"width": "read"}))
    assert entry["to_verify"] == ["length"]
    assert entry["provenance"] == {"length": None, "width": "read", "height": None}


# ── Hashes, determinism, schema ─────────────────────────────────────────


def test_files_are_hashed_and_a_missing_one_is_noted(tmp_path):
    """@brief Positive: the SHA-256 of each existing file. Negative: the absent STEP is not present.

    @param tmp_path The test's temporary folder.
    """
    report, _home, _project_dir, files = _build(tmp_path)
    entries = {entry["role"]: entry for entry in report.files}
    expected = hashlib.sha256(files["symbol"].read_bytes()).hexdigest()
    assert entries["symbol"]["sha256"] == expected and entries["symbol"]["present"]
    assert entries["step"]["sha256"] is None and not entries["step"]["present"]
    assert ("file_missing", (("path", "PART1.3dshapes/PART1.step"),)) in [
        (note.code, note.values) for note in report.notes]


def test_same_inputs_give_byte_identical_json(tmp_path):
    """@brief Two builds of the same inputs give the same bytes; another date changes only the date.

    @param tmp_path The test's temporary folder.
    """
    first, home, project, files = _build(tmp_path)
    second = vr.build_report(**_same_arguments(first, home, project, files, "2026-11-19"))
    later = vr.build_report(**_same_arguments(first, home, project, files, "2026-11-20"))
    assert vr.to_json(first).encode("utf-8") == vr.to_json(second).encode("utf-8")
    one, other = json.loads(vr.to_json(first)), json.loads(vr.to_json(later))
    assert other.pop("date") == "2026-11-20" and one.pop("date") == "2026-11-19"
    assert one == other


def _same_arguments(report, home, project, files, when):
    """@brief The arguments `_build` used, rebuilt, with another date.

    @param report Unused: the arguments are rebuilt from the same constants.
    @param home Fake home folder.
    @param project Project folder.
    @param files Generated files.
    @param when Report date.
    @return Keyword arguments for `build_report`.
    """
    return dict(
        name=NAME, project_dir=project, files=files,
        checks=[Check("OK", "Lettura footprint in KiCad", "Letto."),
                Check("WARN", "Pad stimati", "Pad 1: foro stimato.", remedy="Verifica sul disegno.",
                      code="estimated_pads", pins=("1",))],
        pads=_pads(),
        body=vr.BodyInput(10.0, 5.0, 3.2, {"length": "read", "width": "read", "height": "estimated"}),
        documents=[vr.DocumentInput(project / "documents" / "datasheet.pdf", ("datasheet",))],
        tools=vr.ToolVersions("1.0.10", "10.0.6", "1.1"),
        ai_costs=ProjectCosts(run=2, run_started="2026-11-18T10:00:00+00:00",
                              run_by_model={"openai/model-a": (0.125, 3, 0)},
                              run_cached_by_model={"openai/model-a": 4, "deepseek/model-b": 2}),
        step_models={"system_prompt_single": "", "pad_positions_prompt": "openai/model-a"},
        default_model="openai/model-a",
        images=vr.ImageExport({}, (vr.ReportNote(vr.NOTE_KICAD_MISSING),)),
        report_date=when, home=home)


def test_json_schema_and_review_field(tmp_path):
    """@brief The JSON starts with ``"schema": 2`` (``to_verify`` widened to undeclared provenance);
    the review is a draft without reviewer.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    data = json.loads(vr.to_json(report))
    assert list(data)[:3] == ["schema", "kind", "component"] and data["schema"] == vr.SCHEMA_VERSION == 2
    assert data["review"] == {"state": "bozza", "reviewer": "", "date": ""}
    assert data["tools"] == {"kicadgen": "1.0.10", "kicad": "10.0.6", "freecad": "1.1"}
    with pytest.raises(ValueError):
        vr.ReviewState("approvato")


# ── Documents, AI models ────────────────────────────────────────────────


def test_unrecorded_page_is_said_never_invented(tmp_path):
    """@brief Positive: page None -> «pagina non registrata» and a note. Negative: a given page, no note.

    @param tmp_path The test's temporary folder.
    """
    report, home, project, files = _build(tmp_path)
    assert report.documents[0]["page"] is None
    assert report.documents[0]["sha256"] == hashlib.sha256(b"%PDF-1.4 fake").hexdigest()
    assert vr.NOTE_PAGES_NOT_RECORDED in [note.code for note in report.notes]
    assert "pagina non registrata" in vr.to_html(report)
    paged = vr.build_report(name=NAME, project_dir=project, files=files, home=home,
                            documents=[vr.DocumentInput(project / "documents" / "datasheet.pdf",
                                                        ("datasheet",), page="3")])
    assert paged.documents[0]["page"] == "3"
    assert vr.NOTE_PAGES_NOT_RECORDED not in [note.code for note in paged.notes]


def test_ai_models_come_from_the_cost_ledger_and_steps_are_labelled_configuration(tmp_path):
    """@brief Models of the recorded analysis with calls, cost and cached answers; steps in table order.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    assert report.ai["models"] == [
        {"model": "deepseek/model-b", "calls": 0, "cost_usd": None, "calls_without_cost": 0,
         "cached_answers": 2},
        {"model": "openai/model-a", "calls": 3, "cost_usd": 0.125, "calls_without_cost": 0,
         "cached_answers": 4}]
    assert [entry["step"] for entry in report.ai["configured_steps"]] == [
        "system_prompt_single", "pad_positions_prompt"]
    assert vr.NOTE_AI_STEPS_NOT_RECORDED in [note.code for note in report.notes]


def test_no_ai_record_is_a_note(tmp_path):
    """@brief Negative: no cost ledger and no step configuration -> no AI section, one note.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path, ai_costs=None, step_models=None)
    assert report.ai is None
    assert vr.NOTE_NO_AI_RECORD in [note.code for note in report.notes]


def test_no_check_recorded_is_a_note_an_empty_run_is_not(tmp_path):
    """@brief None checks -> note «no check»; an empty list is a recorded run with no row.

    @param tmp_path The test's temporary folder.
    """
    missing, *_ = _build(tmp_path / "a", checks=None)
    empty, *_ = _build(tmp_path / "b", checks=[])
    assert missing.checks is None and vr.NOTE_NO_CHECK in [n.code for n in missing.notes]
    assert empty.checks == () and vr.NOTE_NO_CHECK not in [n.code for n in empty.notes]


# ── HTML: self-contained, translated headings, data as is ───────────────


def test_html_is_self_contained_and_translates_headings_not_data(tmp_path):
    """@brief Headings go through the translator; names and check texts stay as recorded.

    @param tmp_path The test's temporary folder.
    """
    report, *_ = _build(tmp_path)
    english = {"Corpo": "Body", "Pad del footprint": "Footprint pads", "stimato": "estimated",
               "Superato": "Passed"}

    def translate(source, **values):
        return english.get(source, source).format(**values)

    page = vr.to_html(report, translate=translate, language="en")
    assert '<html lang="en">' in page
    assert "<h2>Body</h2>" in page and "<h2>Footprint pads</h2>" in page
    assert "estimated" in page and "Passed" in page
    assert "Lettura footprint in KiCad" in page and NAME in page
    assert "http" not in page and "<script" not in page.lower() and "<link" not in page.lower()


def test_detect_tool_versions_never_raises_and_never_returns_a_path():
    """@brief Positive: a version line is kept. Negative: a path-like output and failing finders give None."""
    found = vr.detect_tool_versions(kicad_cli_finder=lambda: "kicad-cli.exe",
                                    kicad_version_runner=lambda path: "10.0.6\n",
                                    freecad_finder=lambda: "C:/Program Files/FreeCAD 1.1/bin/freecadcmd.exe")
    assert (found.kicad, found.freecad) == ("10.0.6", "1.1")

    def missing():
        raise OSError("absent")

    unknown = vr.detect_tool_versions(kicad_cli_finder=lambda: "kicad-cli.exe",
                                      kicad_version_runner=lambda path: "C:\\Users\\someone\\kicad\n",
                                      freecad_finder=missing)
    assert (unknown.kicad, unknown.freecad) == (None, None)
    assert vr.detect_tool_versions(kicad_cli_finder=missing, freecad_finder=missing).kicad is None


def test_window_inputs_are_a_documented_signature_only():
    """@brief The main window implements it: the service raises NotImplementedError."""
    with pytest.raises(NotImplementedError):
        vr.report_inputs_from_window_state(object())


def test_pdf_is_written_with_qt_headless(tmp_path, qapp):
    """@brief `to_pdf` prints the HTML into a PDF file with the offscreen Qt platform.

    @param tmp_path The test's temporary folder.
    @param qapp The session QApplication.
    """
    report, *_ = _build(tmp_path)
    target = vr.to_pdf(report, tmp_path / "report.pdf")
    assert target.read_bytes().startswith(b"%PDF")
    assert [path.name for path in tmp_path.glob(".report-*")] == []


# ── Multi-unit symbols (L6) ─────────────────────────────────────────────


def _unit_svg(label):
    """@brief A minimal SVG whose text names the drawing, to check the order.

    @param label Text drawn in the SVG.
    @return The SVG text.
    """
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" viewBox="0 0 20 10">'
            f'<rect x="1" y="1" width="18" height="8" fill="none" stroke="black"/><text>{label}</text></svg>')


def _cli_writing(stems_for_symbol):
    """@brief A fake `run` writing the given SVG stems for the symbol export and one for the footprint.

    @param stems_for_symbol File stems kicad-cli would write for ``sym export svg``.
    @return The `run` callable.
    """
    def run(command, *, timeout, cwd):
        output = Path(command[command.index("-o") + 1])
        stems = stems_for_symbol if command[1] == "sym" else [NAME]
        for stem in stems:
            (output / f"{stem}.svg").write_text(_unit_svg(stem), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def test_every_unit_of_a_multi_unit_symbol_is_embedded_in_order(tmp_path):
    """@brief Positive (L6): kicad-cli's ``NAME_unitN`` and ``NAME_unitN_demorgan`` files give one
    drawing each, in unit order with each De Morgan style after its unit, captioned in the page.
    Negative: a single ``NAME_unit1`` file stays one plain drawing."""
    home, project, files = _project(tmp_path)
    stems = [f"{NAME}_unit2", f"{NAME}_unit1_demorgan", f"{NAME}_unit10", f"{NAME}_unit1"]
    export = vr.export_svg_images(files, NAME, cli="kicad-cli.exe", run=_cli_writing(stems))
    drawings = export.images["symbol"]
    assert [(d.unit, d.demorgan) for d in drawings] == [(1, False), (1, True), (2, False), (10, False)]
    assert [d.svg.split("<text>")[1].split("<")[0] for d in drawings] == [
        f"{NAME}_unit1", f"{NAME}_unit1_demorgan", f"{NAME}_unit2", f"{NAME}_unit10"]
    report = vr.build_report(name=NAME, project_dir=project, files=files, images=export,
                             report_date="2026-11-19", home=home)
    assert [(image["kind"], image["unit"], image["demorgan"]) for image in report.images] == [
        ("symbol", 1, False), ("symbol", 1, True), ("symbol", 2, False), ("symbol", 10, False),
        ("footprint", None, False)]
    page = vr.to_html(report)
    assert "Simbolo, unità 2" in page and "Simbolo, unità 1 (De Morgan)" in page
    single = vr.export_svg_images(files, NAME, cli="kicad-cli.exe", run=_cli_writing([f"{NAME}_unit1"]))
    assert isinstance(single.images["symbol"], str)


def test_several_symbols_none_of_them_the_component_give_no_drawing(tmp_path):
    """@brief Negative (L6): two symbols in the library, neither named like the component -> a
    failure note, never a guess. Positive twin: one of them named like the component is taken."""
    _home, _project_dir, files = _project(tmp_path)
    other = vr.export_svg_images(files, NAME, cli="kicad-cli.exe",
                                 run=_cli_writing(["A_unit1", "A_unit2", "B_unit1", "B_unit2"]))
    assert "symbol" not in other.images
    assert (vr.NOTE_IMAGE_FAILED, (("kind", "symbol"),)) in [(n.code, n.values) for n in other.notes]
    named = vr.export_svg_images(files, NAME, cli="kicad-cli.exe",
                                 run=_cli_writing(["A_unit1", f"{NAME}_unit1", f"{NAME}_unit2"]))
    assert [d.unit for d in named.images["symbol"]] == [1, 2]


def _library_symbol_block(text, name):
    """@brief The top-level ``(symbol "name" ...)`` block of a .kicad_sym text, or None.

    @param text The library text.
    @param name Symbol name.
    @return The block's text with balanced parentheses (strings respected), or None.
    """
    start = text.find(f'\n\t(symbol "{name}"')
    if start < 0:
        return None
    start += 1
    depth, quoted, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            escaped = char == "\\" and not escaped
            if char == '"' and not escaped:
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None


def test_real_kicad_exports_every_unit_of_a_library_symbol(tmp_path):
    """@brief Positive (L6), real kicad-cli (skipped without KiCad): a multi-unit symbol of the official
    library (74LS00, four gates and a power unit, with De Morgan styles), copied alone into a scratch
    library, is drawn once per unit and body style, in unit order."""
    from kicadgen.services import library_footprints
    from kicadgen.services.system_dependencies import find_kicad_cli
    cli = find_kicad_cli()
    root = library_footprints.footprints_root()
    if not cli or root is None:
        pytest.skip("KiCad not installed")
    library = Path(root).parent / "symbols" / "74xx.kicad_sym"
    if not library.is_file():
        pytest.skip("74xx library not installed")
    text = library.read_text(encoding="utf-8")
    block = _library_symbol_block(text, "74LS00")
    if block is None or "(extends" in block:
        pytest.skip("74LS00 not a self-contained symbol in this KiCad")
    version = text.split("(version", 1)[1].split(")", 1)[0].strip()
    symbol_file = tmp_path / "74LS00.kicad_sym"
    symbol_file.write_text(f'(kicad_symbol_lib\n\t(version {version})\n\t(generator "test")\n{block}\n)\n',
                           encoding="utf-8")
    export = vr.export_svg_images({"symbol": symbol_file}, "74LS00", cli=cli)
    drawings = export.images.get("symbol")
    assert isinstance(drawings, tuple) and len(drawings) >= 2, export.notes
    keys = [(d.unit, d.demorgan) for d in drawings]
    assert keys == sorted(keys) and keys[0] == (1, False)
    assert all(d.svg.lstrip().startswith(("<?xml", "<svg")) for d in drawings)


# ── PDF off the GUI thread (L7) ─────────────────────────────────────────


def _pdf_images(data):
    """@brief How many image objects a PDF holds.

    @param data PDF bytes.
    @return The count of ``/Subtype /Image`` objects.
    """
    import re
    return len(re.findall(rb"/Subtype\s*/Image", data))


def test_pdf_drawings_are_qimage_resources_and_print_off_the_gui_thread(tmp_path, qapp):
    """@brief Positive (L7): the drawings become QImage resources (never QPixmap) and a PDF printed from
    a worker thread holds them, like one printed on the GUI thread. Negative: a report without
    drawings has no image object."""
    import threading
    from PyQt6.QtGui import QImage
    home, project, files = _project(tmp_path)
    images = vr.ImageExport({"symbol": (vr.SvgDrawing(_unit_svg("A"), 1), vr.SvgDrawing(_unit_svg("B"), 2)),
                             "footprint": _unit_svg("F")})
    report = vr.build_report(name=NAME, project_dir=project, files=files, images=images,
                             report_date="2026-11-19", home=home)
    page, resources = vr._pdf_page(vr.to_html(report))
    assert len(resources) == 3 and all(isinstance(image, QImage) for _name, image in resources)
    assert "data:image/svg+xml" not in page
    outcome = {}

    def worker():
        """Print the PDF away from the GUI thread."""
        try:
            outcome["data"] = vr.to_pdf(report, tmp_path / "worker.pdf").read_bytes()
        except Exception as exc:  # noqa: BLE001 - reported by the assertion below
            outcome["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(60)
    assert "error" not in outcome and not thread.is_alive()
    on_gui = vr.to_pdf(report, tmp_path / "gui.pdf").read_bytes()
    assert _pdf_images(outcome["data"]) >= 3 and _pdf_images(outcome["data"]) == _pdf_images(on_gui)
    plain = vr.build_report(name=NAME, project_dir=project, files=files, images=vr.ImageExport({}),
                            report_date="2026-11-19", home=home)
    assert _pdf_images(vr.to_pdf(plain, tmp_path / "plain.pdf").read_bytes()) == 0
