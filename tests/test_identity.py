"""@brief Coherent product identity (PIANO-FIX item 3, 2026-09-26)."""
from kicadgen import __version__
from tests.test_photo_inventory_gui import gui


def test_the_title_shows_project_and_version(window):  # noqa: F811
    window.field_name.setText("")
    assert window.windowTitle() == f"KiCadGen {__version__}"
    window.field_name.setText("YOL")
    assert window.windowTitle() == f"YOL — KiCadGen {__version__}"
    assert "KiCadGen-Tool" not in window.windowTitle()


def test_the_about_entry_is_italian_in_the_italian_menu(window):  # noqa: F811
    """@brief Negativo: nessuna parola inglese nel menu italiano."""
    assert window.action_about.text() == "Informazioni su KiCadGen"
    # Tabs named by the object they hold (user, 2026-11-27).
    assert window.tabs.tabText(gui.TAB_PREVIEW) == "Footprint"
    assert window.tabs.tabText(gui.TAB_SYMBOL) == "Simbolo"


def test_an_old_database_gets_the_corrected_texts(tmp_path):
    """@brief Positivo: i testi vecchi rimasti uguali all'originale vengono sostituiti.

    Every former tab name a database may hold (the 2026-09-26 spelling and the names before
    2026-11-27) becomes the current one, in each language.
    """
    from kicadgen.services.analysis_profiles import ProfileStore
    from kicadgen.services.i18n import DEFAULT_TRANSLATIONS, SUPERSEDED_DEFAULTS
    database = tmp_path / "profiles.sqlite3"
    store = ProfileStore(database)
    # Read from the superseded table itself (review of 2026-11-27, T7: the hand-written
    # list had lost German «Elektrisches Symbol»), so the test cannot drift from it.
    former = [(key, language, old, DEFAULT_TRANSLATIONS[key][language])
              for key in ("tab.preview.name", "tab.symbol.name")
              for language, olds in SUPERSEDED_DEFAULTS[key].items() for old in olds]
    assert ("tab.symbol.name", "de", "Elektrisches Symbol", "Symbol") in former
    assert ("tab.preview.name", "it", "Anteprima FootPrint", "Footprint") in former
    for key, language, old, new in former:
        with store._connect() as connection:
            connection.execute("UPDATE translations SET text=? WHERE key=? AND language=?",
                               (old, key, language))
        assert ProfileStore(database).translation(key, language) == new, (key, language, old)


def test_a_tab_name_the_user_edited_is_kept(tmp_path):
    """@brief Negativo: un nome di scheda scritto dall'utente non e' un vecchio testo e resta."""
    from kicadgen.services.analysis_profiles import ProfileStore
    database = tmp_path / "profiles.sqlite3"
    store = ProfileStore(database)
    with store._connect() as connection:
        connection.execute("UPDATE translations SET text='Il mio simbolo' "
                           "WHERE key='tab.symbol.name' AND language='it'")
    assert ProfileStore(database).translation("tab.symbol.name", "it") == "Il mio simbolo"
