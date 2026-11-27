"""@brief Shared Qt fixtures of the test suite: one QApplication and the MainWindow harness.

`tests/conftest.py` imports the fixtures defined here, so every test module can
request `qapp`, `app` and `window` without importing them. Before, 36+ modules
imported `window` from `test_photo_inventory_gui.py`, which shadowed it with
their own test arguments (545 pyflakes «redefinition of unused 'window'»).

The conftest must stay importable in an environment without PyQt6: Qt is
imported inside the fixtures (only `PreviewStub` needs it at import time, and
is simply absent without Qt), and the fixtures skip their tests instead.
"""
import gc
import os

import pytest

#: The single QApplication of the process, kept alive by this module binding.
#:
#: `QApplication.instance() or QApplication([])` in a fixture is not enough:
#: the C++ object is owned by Python, so when the local reference disappears at
#: the end of the test the QApplication is DESTROYED and the next test builds a
#: new one. Destroying it makes sip invalidate every existing wrapper while the
#: Python event filters (AnalysisOverlay installs one) create new ones: sip's
#: internal table is reallocated during its own traversal and a freed pointer
#: remains. From then on `findChildren` may return destroyed objects, and the
#: first code that touches them in bulk -- the translation pass in
#: `MainWindow.__init__` -- died of a segmentation fault at random during the
#: session (measured: about 1 run in 2 of test_photo_inventory_gui.py, 0 in 12
#: after the module binding).
#:
#: Reusing `_APP` as a FALLBACK when `QApplication.instance()` is None would be
#: the opposite of a safety net: that case happens exactly when the C++ object
#: was destroyed under a live Python reference, and a dead sip wrapper is still
#: true in an `or`. A DESTROYED QApplication would be returned and every later
#: test would die with «wrapped C/C++ object ... has been deleted».
_APP = None

#: The methods of the guided KiCad tab's check that the `window` fixture
#: replaces (see the fixture); each stand-in carries the real one as `real`.
KICAD_CHECK_METHODS = ("_kicad_check_state", "_schedule_kicad_check")


def use_real_kicad_check(window):
    """@brief Give one window back the real gate and automatic start of the KiCad tab's check.

    @param window A MainWindow made by the `window` fixture.
    @note Bound on the instance, so the class patch of the fixture stays for
        every other window and is undone with the fixture as usual. The real
        method is read from the stand-in itself: this module is imported under
        two names (`qt_fixtures`, `tests.qt_fixtures`), so module state would
        not be shared.
    """
    import types
    for name in KICAD_CHECK_METHODS:
        function = type(window).__dict__[name]
        setattr(window, name, types.MethodType(getattr(function, "real", function), window))


def application():
    """@brief Return the process QApplication, creating and pinning it when needed.

    @return The running QApplication, also stored in the module-level `_APP`.
    @note `QApplication.instance()` is always consulted first, never `_APP`
        (see the note on `_APP`). The offscreen platform is the default, as the
        GUI test modules set it at import time.
    """
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    _APP = QApplication.instance() or QApplication([])
    return _APP


def release_leftover_input() -> bool:
    """@brief Release the mouse buttons and keyboard modifiers a previous test left «held» in the process.

    @return True when something was held and has been released; False when
        the state was already neutral or there is no QApplication (nothing
        is sent, nothing is created).
    @throws RuntimeError When a button or modifier is still held after the
        releases: the neutral state is checked, not assumed (review R2 of
        2026-11-19, L3).
    @note Every held button is released, not a fixed list: each set bit of
        `QGuiApplication.mouseButtons()` (Left ... ExtraButton24) gets its
        own release.
    @note Why (HANDOFF 19/11, M10b task B): Qt 6.11 stamps every
        `QTest.mouseMove` with `QGuiApplication.keyboardModifiers()` and
        `mouseButtons()`, the LAST state any input event carried, process
        wide. A test whose last event was a Shift click
        (`test_symbol_measure_parity.py::test_symbol_clear_measures_also_drops_the_pending_point`)
        left Shift held, so the first hover of the next test was «free»
        (Shift = no object snap) and
        `test_footprint_measure_parity.py::test_footprint_a_click_anywhere_on_the_copper_takes_the_pad_centre_with_its_tag`
        failed only after it. A real user's Shift is real: the product reads
        the event as it must; the leak is the test harness's. The release
        events go to a widget that is never shown, so no view of the test
        sees them.
    """
    try:
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication, QWidget
    except ImportError:
        return False
    if QApplication.instance() is None:
        return False
    buttons = QGuiApplication.mouseButtons()
    modifiers = QGuiApplication.keyboardModifiers()
    if buttons == Qt.MouseButton.NoButton and modifiers == Qt.KeyboardModifier.NoModifier:
        return False
    sink = QWidget()
    try:
        # Every held button, whichever it is (review R2 of 2026-11-19, L3: a
        # fixed list of five left an ExtraButton4 held): each set bit of the
        # state is one button, released on its own.
        held = buttons.value
        for bit in range(held.bit_length()):
            if held & (1 << bit):
                QTest.mouseRelease(sink, Qt.MouseButton(1 << bit), Qt.KeyboardModifier.NoModifier, QPoint(0, 0))
        # A Shift release carrying no modifier resets the whole modifier
        # state (Shift, Control, Alt, Meta alike), measured on Qt 6.11.
        QTest.keyRelease(sink, Qt.Key.Key_Shift, Qt.KeyboardModifier.NoModifier)
    finally:
        # Deleted now, not with deleteLater: a pending top-level widget would
        # look like a leftover of the test to `_collect_new_top_level_widgets`.
        from PyQt6 import sip
        sip.delete(sink)
    # Verified, never assumed: a state the releases above could not clear
    # would make the next test order-dependent again, silently.
    left_buttons = QGuiApplication.mouseButtons()
    left_modifiers = QGuiApplication.keyboardModifiers()
    if left_buttons != Qt.MouseButton.NoButton or left_modifiers != Qt.KeyboardModifier.NoModifier:
        raise RuntimeError(f"input state still held after the release: buttons {left_buttons!r}, "
                           f"modifiers {left_modifiers!r}")
    return True


@pytest.fixture(scope="session")
def qapp():
    """@brief The single QApplication of the test session.

    @return The QApplication, pinned by `_APP` for the whole session.
    @note Skips the requesting test when PyQt6 is not installed.
    """
    pytest.importorskip("PyQt6")
    return application()


@pytest.fixture
def app(qapp):
    """@brief Alias of `qapp` for the modules whose tests ask for `app`.

    @param qapp The session QApplication.
    @return The same QApplication object.
    """
    return qapp


try:
    from PyQt6.QtWidgets import QWidget
except ImportError:  # Suite without Qt: the Qt fixtures skip their tests.
    QWidget = None

if QWidget is not None:
    class PreviewStub(QWidget):
        """@brief Qt stand-in of `Preview3DVtk`: no VTK render window, every call is a no-op.

        @note `window` reads this module attribute at call time, so a test may
            monkeypatch `qt_fixtures.PreviewStub` to build the window with
            another viewer (see test_gui_block_d.py).
        """
        def fit_view(self): pass
        def clear_preview(self): pass
        def render_params(self, *args): pass
        def render_mesh(self, path): pass
        def set_pin_numbers(self, checked): pass


@pytest.fixture
def window(qapp, monkeypatch, tmp_path):
    """@brief MainWindow with the 3D preview stubbed, as a user who already set up the project.

    @param qapp The session QApplication.
    @param monkeypatch pytest fixture; every patch is undone after the window is destroyed.
    @param tmp_path Library root of the window.
    @return Yields the MainWindow; it is destroyed inside the test by `shutdown_main_window`.
    @note Tests that need one of the real behaviours replaced here (API key
        request, type requirement, contact style question, board size known)
        restore it themselves; those rules have their own test modules.
    """
    pytest.importorskip("pyvistaqt")
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QMessageBox
    from kicadgen.gui import main_window as gui
    app = qapp
    monkeypatch.setattr(gui, "Preview3DVtk", PreviewStub)
    monkeypatch.setattr(gui, "load_config", lambda: {"component_type": "", "system_prompt": ""})
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(gui, "DEFAULT_LIBRARY_ROOT", tmp_path)
    # Questi test simulano chi ha gia' configurato l'AI: dal 26/09 i comandi a
    # pagamento chiedono la chiave prima di partire (`_ensure_api_key`). Una
    # chiave finta, mai usata in rete (i lavori AI sono sostituiti nei test);
    # il caso senza chiave ha i suoi test in test_ai_account_menu.py.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-fixture")
    # The suite must not depend on what is installed on the machine that
    # runs it (CI review 2026-10-27, I1). `MainWindow.__init__` probes
    # FreeCAD once (`find_freecadcmd`) and, when it is missing, starts with
    # `_freecad_available = False` and the STEP group off: on the GitHub
    # runner, which has no FreeCAD, 19 tests of the generation flow then
    # exercised the footprint-only path instead of their contract. Here the
    # probe answers as on the developer's PC; FreeCAD is never run by these
    # tests (the CAD workers are replaced). The «FreeCAD missing» branch has
    # its own tests, which set `_freecad_available = False` themselves
    # (tests/test_board_pipeline.py, tests/test_generated_files_alignment.py).
    monkeypatch.setattr(gui, "find_freecadcmd", lambda: "freecadcmd")
    # The same for KiCad (review 2026-11-15, M12): the window looks KiCad up
    # through `detect_external_applications` -- the PCB Editor of the
    # preview, the kicad-cli version a project install warns about and the
    # GLOBAL fp-lib-table `_other_scope_table` reads for a shadowing row --
    # and on the developer's PC that ran the real kicad-cli and read the real
    # %APPDATA%\kicad\<version>\fp-lib-table. Here KiCad is absent, as on the
    # GitHub runner; a test that needs it fakes it (and its global table)
    # itself, after this fixture (e.g. `dialogs` in
    # tests/test_generated_files_alignment.py).
    from kicadgen.services.system_dependencies import ExternalApplications
    monkeypatch.setattr(gui, "detect_external_applications", lambda: ExternalApplications(
        kicad_cli=None, freecadcmd="freecadcmd", pcbnew=None))

    def no_global_table(*_args, **_kwargs):
        # Reached only by a test that fakes kicad-cli without its table:
        # never the developer's real KiCad configuration.
        from kicadgen.services.kicad_library import KiCadLibraryError
        raise KiCadLibraryError("global table not faked by this test", code="global_table_missing",
                                path="(not faked)")
    monkeypatch.setattr(gui, "resolve_global_fp_lib_table", no_global_table)
    # The guided KiCad tab (2026-11-15) runs the component check by itself
    # and gates the installations on its outcome. These tests start from a
    # CHECKED component -- their contract is elsewhere -- and never run
    # kicad-cli behind their back. The check, its automatic start and its
    # gate have their own tests (tests/test_kicad_guided_tab.py), which
    # restore the real methods.
    def checked(self):
        # The state of a component whose check passed: the gate, the step-3
        # sentence and the buttons agree, as after a real clean check.
        return "ok"

    def no_automatic_check(self):
        return None
    checked.real = gui.MainWindow.__dict__["_kicad_check_state"]
    no_automatic_check.real = gui.MainWindow.__dict__["_schedule_kicad_check"]
    monkeypatch.setattr(gui.MainWindow, "_kicad_check_state", checked)
    monkeypatch.setattr(gui.MainWindow, "_schedule_kicad_check", no_automatic_check)
    w = gui.MainWindow()
    # Geometry/lifecycle tests inject their document selection independently of
    # the guided uploader; uploader integration has dedicated tests.
    def selected_documents():
        paths = [w._docs_dir() / w.docs_list.item(i).text() for i in range(w.docs_list.count())
                 if w.docs_list.item(i).checkState() == Qt.CheckState.Checked]
        if not paths:
            raise ValueError('Nessun documento nel test.')
        return paths, None
    monkeypatch.setattr(w, '_selected_documents', selected_documents)
    # Dal 26/09 l'analisi non parte senza tipologia (_extract_block_reason).
    # Questi test riguardano altro e girano con la tipologia «(non
    # specificata)» di sempre: qui conta solo il nome. La regola ha i suoi
    # test in test_type_required.py, che rimettono il metodo vero.
    # Anche le quote della scheda: dal 26/09 sono «ignote» finche' un'analisi o
    # l'utente non le dichiarano, e il pretest le chiederebbe con una modale.
    # Questi test partono con le quote dei campi, come prima; il caso delle
    # quote ignote ha i suoi test in test_board_size_known.py.
    w._board_size_known = True
    # Dal 26/09 lo stile dei contatti castellated che la foto non mostra si
    # CHIEDE all'utente con una piccola finestra modale. Questi test simulano
    # chi risponde «Mezzo foro + foro passante», lo stile che prima veniva
    # messo da solo: i loro contratti restano quelli di prima. La domanda, la
    # rinuncia e il blocco hanno i loro test in test_contact_style_gui.py.
    monkeypatch.setattr(w, '_ask_contact_style', lambda sides: gui.default_contact_style())
    monkeypatch.setattr(w, '_extract_block_reason',
                        lambda: "" if w._component_name() else
                        "Crea o apri prima un progetto (menu File).")
    # Il campo del nome nasce vuoto e senza nome non si carica ne' si estrae
    # nulla: questi test riguardano altro, quindi partono come chi ha gia'
    # scritto il nome. Il blocco ha i suoi test dedicati.
    w.field_name.setText("Componente_di_prova")
    yield w
    shutdown_main_window(w, app)


def shutdown_main_window(w, app):
    """@brief Destroy a test MainWindow now, inside the test that owns it.

    @param w Window to dispose of (it may already be closed or deleted).
    @param app The running QApplication.
    @note Order matters (HANDOFF 113): the QThread workers the window owns are
        joined first, because closing refuses and destroying aborts while one
        runs; then the window is closed (signals of its children blocked by
        `closeEvent`), deleted with deleteLater and the deferred deletion is
        delivered, and a garbage collection frees the Python side. Otherwise
        the collector destroyed the window during a later test, whose fakes
        were then called by the dying widgets. A worker that does not stop in
        time keeps the window alive for the session instead of crashing it.
    @note The window is NOT frozen (2026-10-15). pytest still references it
        here (`item.funcargs`), so the old gc.freeze() pinned its whole Python
        graph, and the sip wrappers that graph kept, for the rest of the
        session. Instead the attributes of the destroyed window are dropped
        (`_release_destroyed_window`), so what is reachable ONLY through them
        is collected right here, while the test's fakes and guards are still
        installed. Not everything goes now: objects the test or its other
        fixtures still reference survive, and the `monkeypatch` fixture,
        torn down after this one, writes the attributes it patched on the
        window back onto the cleared wrapper (the class's bound methods, or
        whatever instance value the test replaced), which recreates small
        window -> value -> window cycles. Those, and the wrapper itself, are
        collected once pytest releases the test, by the guarded post-test
        collection (`conftest.request_post_test_collection`).
    """
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent, QThread
    from PyQt6.QtWidgets import QApplication
    from conftest import (_GRAVEYARD, _THREAD_LEAKS, _current_test, join_qthreads,
                          request_post_test_collection)
    if sip.isdeleted(w):
        _release_destroyed_window(w)
        gc.collect()
        request_post_test_collection()
        return
    workers = [value for value in vars(w).values() if isinstance(value, QThread)]
    workers += [worker for worker in (getattr(w, "_abandoned_workers", None) or [])
                if isinstance(worker, QThread)]
    leaked = join_qthreads(workers)
    app.processEvents()
    if leaked:
        # Deliberately kept alive, graph included: freeing a running QThread
        # is a qFatal, and its slots may still reach the window's attributes.
        _GRAVEYARD.append(w)
        _GRAVEYARD.extend(leaked)
        _THREAD_LEAKS.append((_current_test(), "MainWindow workers: " + ", ".join(
            type(worker).__qualname__ for worker in leaked)))
        return
    w.close()
    app.processEvents()
    if not sip.isdeleted(w):
        w.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app.processEvents()
    _release_destroyed_window(w)
    del w
    gc.collect()
    request_post_test_collection()


def _release_destroyed_window(w) -> None:
    """Drop the Python attributes of a window whose C++ object is already destroyed.

    The attributes (dialogs, scenes, kept graphics items, workers, closures)
    are reachable from the wrapper, and the wrapper from pytest until the
    test is over: without this they could only be collected between tests,
    with the test's monkeypatches already undone and no network guard. Only
    what no other live object references is freed by the caller's
    collection; values monkeypatch restores later land back on the wrapper
    and are freed after the test (see `shutdown_main_window`). A window that
    still exists on the C++ side is left untouched, because its widgets may
    still call back into those attributes.
    """
    from PyQt6 import sip
    if not sip.isdeleted(w):
        return
    try:
        vars(w).clear()
    except TypeError:       # a wrapper without __dict__ holds nothing to drop
        pass
