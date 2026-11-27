"""@brief Review of the third round, 2026-11-21 (fixer J1), M3-L2: the stamp of a model the report worker reads later.

The stamp was (size, modification time): on NTFS a write is stamped with the
system clock (1-16 ms), so a same-size replacement within one tick went
unseen about one time in three. The file ID (`st_ino`) and `st_ctime_ns` are
part of it now:

1. a staged file of the same size and modification time put in place
   (`os.replace`, the way a publication writes) is refused;
2. negative: the same file, read or touched to the same time, is accepted;
   the file's own metadata alone never refuses it;
3. the stated limit: a rewrite IN PLACE of the same size within the tick is
   not seen (no stat field tells it; hashing would need the GUI-thread read
   R1-F4 removed).

The strengthened tests of the window's worker live in
`test_fix_1121_h1_report.py` (`_replaced_alike`). No AI, no network, no
kicad-cli.
"""
import os

import pytest

from kicadgen.services import verification_report as vr
from test_fix_1121_h1_report import _files, _replaced_alike


def test_the_stamp_carries_the_file_id_and_the_ctime(tmp_path):
    files = _files(tmp_path)
    stamp = vr.stat_component_files(files)["step"]
    info = os.stat(files["step"])
    assert stamp == (info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns)


def test_a_file_replaced_alike_is_refused(tmp_path):
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    before = os.stat(files["wrl"]).st_ino
    _replaced_alike(files["wrl"])
    assert os.stat(files["wrl"]).st_ino != before, "a replaced file has another file ID"
    with pytest.raises(vr.ComponentFileChanged) as raised:
        vr.read_deferred_files(files, stamps)
    assert raised.value.path == files["wrl"]


def test_the_same_file_read_or_touched_to_its_own_time_is_accepted(tmp_path):
    """Negative: nothing replaced, the stamp holds: a read, and a utime to the same times, change no stamp field."""
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    files["step"].read_bytes()
    info = os.stat(files["step"])
    os.utime(files["step"], ns=(info.st_atime_ns, info.st_mtime_ns))
    assert vr.read_deferred_files(files, stamps)["step"] == b"ISO-10303-21; step"


def test_an_in_place_rewrite_alike_is_the_stated_limit(tmp_path):
    """Stated limit, pinned so a change of it is seen: same size, same time, same file: not told apart."""
    files = _files(tmp_path)
    stamps = vr.stat_component_files(files)
    info = os.stat(files["step"])
    files["step"].write_bytes(b"ISO-10303-21; STEP")      # same length, written in place
    os.utime(files["step"], ns=(info.st_atime_ns, info.st_mtime_ns))
    if vr._file_stamp(files["step"]) != tuple(stamps["step"]):
        pytest.skip("this file system changes the ctime on a write: the limit does not apply here")
    assert vr.read_deferred_files(files, stamps)["step"] == b"ISO-10303-21; STEP"
