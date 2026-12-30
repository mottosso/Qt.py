"""End to end tests of Qt_convert_enum.py

Converts code using the baked ENUM_DATA with the Qt binding and Qt.py imports
blocked, like a python environment without any Qt binding installed.
Requires astroid, run using `tox -e convert`.
"""

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

CODE_PATH = Path(__file__).parent / "src" / "Qt_convert_enum.py"
# Runs the script passed as the first argument with Qt bindings and Qt.py blocked
BLOCKED = (
    "import runpy, sys; "
    "sys.modules.update(dict.fromkeys(['PySide2', 'PySide6', 'Qt'])); "
    "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
)

# Set by setUpModule, the temp dir for test files
TEMPDIR = Path()


def setUpModule():
    global TEMPDIR
    TEMPDIR = Path(tempfile.mkdtemp())


def tearDownModule():
    shutil.rmtree(TEMPDIR)


def convert(*args, cwd=None, env=None):
    """Run Qt_convert_enum.py without any Qt binding or Qt.py."""
    cmd = [sys.executable, "-c", BLOCKED, str(CODE_PATH)]
    cmd.extend(str(arg) for arg in args)
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        cwd=cwd,
        env={**os.environ, **(env or {})},
    )


def show(mode):
    """Returns the json output of `--show mode`."""
    proc = convert("--show", mode)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def write_code(code_dir, files):
    """Write the dedented code for each filename in files to code_dir."""
    for name, code in files.items():
        path = code_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(code))


def test_python_version():
    """An unsupported python version shows an error instead of running."""
    # astroid is blocked as it also checks the python version when imported
    code = (
        "import runpy, sys; sys.modules['astroid'] = None; "
        "sys.version_info = (3, 8, 20); "
        "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(CODE_PATH), "--show", "map"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr.strip() == "Qt_convert_enum.py requires python 3.9 or newer."
    assert not proc.stdout


def test_show_map():
    """Test enum map generation for conversion from short to long enums"""
    data = show("map")
    assert data["BINDING_INFO"].startswith("PySide2==5.15")
    assert data["Qt.WindowActive"] == "Qt.WindowState.WindowActive"
    assert data["QAbstractItemView.Box"] == "QAbstractItemView.Shape.Box"
    assert data["QFrame.Box"] == "QFrame.Shape.Box"
    assert data["QTreeWidget.Box"] == "QTreeWidget.Shape.Box"
    assert data["QStyle.CC_ComboBox"] == "QStyle.ComplexControl.CC_ComboBox"
    # Aliases removed from Qt6 use the alias Qt6 still has
    assert data["Qt.MidButton"] == "Qt.MouseButton.MiddleButton"
    assert data["QPalette.Background"] == "QPalette.ColorRole.Window"
    # Qt6 renumbered this enum, in PySide6 Tokelau's old value is Slovenia
    assert data["QLocale.Tokelau"] == "QLocale.Country.TokelauCountry"
    # Enums without a Qt6 equivalent are listed so they aren't converted
    no_qt6 = data["NO_QT6_EQUIVALENT"]
    assert "QLocale.Ahom" in no_qt6  # Only the member was removed
    assert no_qt6["Qt.WA_MacNoShadow"] == ""
    # Qt6 moved this class to QtSvgWidgets
    assert "QGraphicsSvgItem.ItemMatrixChange" in no_qt6
    assert "QGraphicsSvgItem.ItemIsMovable" not in no_qt6
    # Enums Qt6 moved have a suggested replacement
    page_size = "QPageSize(QPageSize.PageSizeId.A4)"
    assert no_qt6["QPrinter.A4"] == page_size
    assert no_qt6["QPdfWriter.A4"].startswith(f"{page_size}, PySide2")
    assert no_qt6["QPagedPaintDevice.A4"].startswith(f"{page_size}, PySide2")
    assert no_qt6["QPrinter.Landscape"] == (
        "QPageLayout.Orientation.Landscape with setPageOrientation()"
    )
    assert no_qt6["QLineF.NoIntersection"] == (
        "QLineF.IntersectionType.NoIntersection, Qt6 only"
    )
    assert no_qt6["QLibraryInfo.DataPath"] == (
        "QLibraryInfo.LibraryPath.DataPath, Qt6 only"
    )
    # The new enums don't have these names so nothing is suggested
    assert no_qt6["QPrinter.NPageSize"] == ""
    assert no_qt6["QLibraryInfo.ImportsPath"] == ""
    assert "Qt.MidButton" not in no_qt6
    assert "QFrame.Box" not in no_qt6
    # Values that aren't enum members like the running Windows version
    assert "QSysInfo.WindowsVersion" not in data


def test_show_modules():
    """Test enum map generation modules data structure"""
    data = show("modules")
    assert data["QtCore"]["Qt.WindowActive"] == ["Qt.WindowState.WindowActive"]
    assert data["QtWidgets"]["QAbstractItemView.Box"] == ["QAbstractItemView.Shape.Box"]
    assert data["QtWidgets"]["QFrame.Box"] == ["QFrame.Shape.Box"]
    assert data["QtWidgets"]["QTreeWidget.Box"] == ["QTreeWidget.Shape.Box"]
    assert data["QtWidgets"]["QStyle.CC_ComboBox"] == [
        "QStyle.ComplexControl.CC_ComboBox"
    ]


enum_file_1 = textwrap.dedent(
    """
    # a comment Qt.WindowActive with an enum. This file uses enums from super-classes
    if QAbstractItemView.Box:
        print(QTreeWidget.Box)
        print(QFrame.Box)
        # Note: Not using a Qt class so this will only be found by the --partial check
        self.Box
    """
)


enum_file_2 = textwrap.dedent(
    """
    # a comment QStyle.CC_ComboBox that has a enum in it
    print(QFrame.Box)
    print(self.Box)
    """
)


enum_check = textwrap.dedent(
    """\
    '__init__.py': Replace 'Qt.WindowActive' => 'Qt.WindowState.WindowActive' (1)
    '__init__.py': Replace 'QAbstractItemView.Box' => 'QAbstractItemView.Shape.Box' (1)
    '__init__.py': Replace 'QFrame.Box' => 'QFrame.Shape.Box' (1)
    '__init__.py': Replace 'QTreeWidget.Box' => 'QTreeWidget.Shape.Box' (1)
    'api{slash}example.py': Replace 'QFrame.Box' => 'QFrame.Shape.Box' (1)
    'api{slash}example.py': Replace 'QStyle.CC_ComboBox' => 'QStyle.ComplexControl.CC_ComboBox' (1)
    """
).format(slash=os.sep)


def test_convert_files():
    """Test the output, --check, --write and --partial modes"""
    code_dir = TEMPDIR / "files"
    init_file = code_dir / "__init__.py"
    example_file = code_dir / "api" / "example.py"
    write_code(code_dir, {"__init__.py": enum_file_1, "api/example.py": enum_file_2})

    # Test the dry run mode text output. "--check" returns 1 if any
    # enums require changes.
    proc = convert(code_dir, "--check")
    assert proc.returncode == 1, proc.stderr
    assert enum_check in proc.stdout
    # The number of changes are added to the end of the output
    assert "6 enums require changes." in proc.stdout

    # Test actually updating the files. "--check" is respected in --write mode
    proc = convert(code_dir, "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    assert enum_check in proc.stdout
    assert "6 enums changed." in proc.stdout

    check = enum_file_1.replace("WindowActive", "WindowState.WindowActive")
    name_re = re.compile(r"(?<!self)\.Box")
    check = name_re.sub(".Shape.Box", check)
    assert init_file.read_text() == check

    check = enum_file_2.replace("CC_ComboBox", "ComplexControl.CC_ComboBox")
    check = name_re.sub(".Shape.Box", check)
    assert example_file.read_text() == check

    # Check using `--partial`
    proc = convert(code_dir, "--partial", "-v")
    assert proc.stdout == textwrap.dedent(
        """\
        File: "__init__.py", line:7, for Box
            self.Box
        File: "api{slash}example.py", line:4, for Box
            print(self.Box)
        2 partial enums found.
        """
    ).format(slash=os.sep)


def test_blocked():
    """Check the Qt imports are blocked, so the tests prove they aren't needed.

    `--generate` has to import Qt.py so it fails if the import is blocked.
    """
    proc = convert("--generate", TEMPDIR / "enums.json")
    assert proc.returncode != 0
    assert "import of Qt halted" in proc.stderr


def test_convert():
    """Convert short enums using the baked ENUM_DATA."""
    code_dir = TEMPDIR / "convert"
    write_code(
        code_dir,
        {
            "widget.py": """\
                from Qt import QtCore
                from Qt.QtWidgets import QFrame


                class Frame(QFrame):
                    def method(self):
                        self.setFrameShape(self.Box)
                        return QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop

                    def is_middle(self, event):
                        return event.button() == QtCore.Qt.MidButton
                """
        },
    )

    proc = convert(code_dir, "--infer", "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    assert "4 enums changed." in proc.stdout
    # Qt.MidButton was removed from Qt6, it uses the Qt6 name not MidButton
    assert (code_dir / "widget.py").read_text() == textwrap.dedent(
        """\
        from Qt import QtCore
        from Qt.QtWidgets import QFrame


        class Frame(QFrame):
            def method(self):
                self.setFrameShape(QFrame.Shape.Box)
                return QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop

            def is_middle(self, event):
                return event.button() == QtCore.Qt.MouseButton.MiddleButton
        """
    )

    # Converted code doesn't need any more changes
    proc = convert(code_dir, "--infer", "--check")
    assert proc.returncode == 0, proc.stdout
    assert "0 enums require changes." in proc.stdout


def test_convert_no_qt6():
    """Enums without a Qt6 equivalent are reported but not converted."""
    code_dir = TEMPDIR / "no_qt6"
    code = """\
        from Qt import QtCore
        from Qt.QtPrintSupport import QPrinter


        class Printer(QPrinter):
            def method(self):
                self.setPageSize(self.A4)
                return QPrinter.A4, QPrinter.A4, QtCore.Qt.MidButton


        # Nothing is suggested for this enum
        QtCore.Qt.WA_MacNoClickThrough
        # Fully qualified enums are not reported
        QtCore.Qt.WidgetAttribute.WA_MacNoShadow
        """
    write_code(code_dir, {"example.py": code})
    msg = (
        "has no Qt6 equivalent, fix manually: use QPageSize(QPageSize.PageSizeId.A4)\n"
    )
    report = f"'example.py':8: 'QPrinter.A4' {msg}" * 2
    infer_report = f"'example.py':7: 'self.A4' (QPrinter.A4) {msg}"
    summary = "enums have no Qt6 equivalent and need to be fixed manually."

    # `--check` includes the enums that need to be fixed manually
    proc = convert(code_dir, "--check")
    assert proc.returncode == 1, proc.stderr
    assert report in proc.stdout
    assert (
        "'example.py':12: 'Qt.WA_MacNoClickThrough' has no Qt6 equivalent, "
        "fix manually\n"
    ) in proc.stdout
    assert "self.A4" not in proc.stdout
    assert f"1 enums require changes.\n3 {summary}" in proc.stdout

    proc = convert(code_dir, "--infer", "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    assert report in proc.stdout
    assert proc.stdout.count(infer_report) == 1
    assert f"1 enums changed.\n4 {summary}" in proc.stdout
    # Only MidButton is converted
    check = textwrap.dedent(code).replace("MidButton", "MouseButton.MiddleButton")
    assert (code_dir / "example.py").read_text() == check

    # They are still reported until they are fixed
    proc = convert(code_dir, "--infer", "--check")
    assert proc.returncode == 1, proc.stderr
    assert f"0 enums require changes.\n4 {summary}" in proc.stdout


def test_convert_pyqt6_missing():
    """Enums PyQt6 doesn't have are converted and show a warning."""
    code_dir = TEMPDIR / "pyqt6_missing"
    code = """\
        from Qt import QtCore
        from Qt.QtCore import QFile


        class File(QFile):
            def method(self):
                return self.NoOptions


        areas = QtCore.Qt.DockWidgetArea_Mask, QtCore.Qt.AlignLeft
        QtCore.Qt.MPenStyle
        """
    write_code(code_dir, {"example.py": code})
    warnings = [
        "'example.py':7: Warning: 'QFile.MemoryMapFlags.NoOptions' doesn't exist in "
        "PyQt6: PyQt6 names the enum MemoryMapFlag\n",
        "'example.py':10: Warning: 'Qt.DockWidgetArea.DockWidgetArea_Mask' doesn't "
        "exist in PyQt6: use AllDockWidgetAreas\n",
        # Nothing is suggested for this enum
        "'example.py':11: Warning: 'Qt.PenStyle.MPenStyle' doesn't exist in PyQt6\n",
    ]

    proc = convert(code_dir, "--infer", "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    for warning in warnings:
        assert proc.stdout.count(warning) == 1, proc.stdout
    assert proc.stdout.count("Warning:") == 3
    assert "4 enums changed.\n3 converted enums don't exist in PyQt6" in proc.stdout
    check = textwrap.dedent(code)
    for old, new in (
        ("self.NoOptions", "QFile.MemoryMapFlags.NoOptions"),
        ("Qt.DockWidgetArea_Mask", "Qt.DockWidgetArea.DockWidgetArea_Mask"),
        ("Qt.AlignLeft", "Qt.AlignmentFlag.AlignLeft"),
        ("Qt.MPenStyle", "Qt.PenStyle.MPenStyle"),
    ):
        check = check.replace(old, new)
    assert (code_dir / "example.py").read_text() == check

    # Fully qualified enums don't show the warning
    proc = convert(code_dir, "--infer", "--check")
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout == "0 enums require changes.\n"


def test_convert_infer_fstring():
    """`--infer` doesn't modify unrelated code for enums in f-strings.

    Before python 3.12 the location of code in multi-line f-strings can be wrong.
    """
    code_dir = TEMPDIR / "infer_fstring"
    code = textwrap.dedent(
        """\
        from Qt.QtWidgets import QFrame


        class Frame(QFrame):
            def method(self):
                print(f"{self.Box} {self.Box:>4}")
                return f'''
          {self.Box} text
        {self.Panel}''', self.Box, self . Panel
        """
    )
    write_code(code_dir, {"example.py": code})
    proc = convert(code_dir, "--infer", "--write")
    assert proc.returncode == 0, proc.stderr
    result = (code_dir / "example.py").read_text()

    # Enums that can be located are converted
    assert 'print(f"{QFrame.Shape.Box} {QFrame.Shape.Box:>4}")' in result
    assert "''', QFrame.Shape.Box, QFrame.Shape.Panel\n" in result
    # The others are either converted or left for the --partial check
    result = result.replace("QFrame.Shape.", "self.")
    assert result == code.replace("self . Panel", "self.Panel")


def test_convert_code_only():
    """`--code-only` skips enums in comments and strings."""
    code_dir = TEMPDIR / "code_only"
    path = code_dir / "example.py"
    code_dir.mkdir()
    # Uses a byte order mark, non-ascii text and "\\r\\n" to check the text location
    code = textwrap.dedent(
        """\
        \ufeff"é QFrame.Box"; print("é", QFrame.Box)  # é QFrame.Box, Qt.MPenStyle
        '\'\'
        QFrame.Box and QPrinter.A4 é
        '\'\'
        print(rb"QFrame.Box", QPrinter.A4, "QPrinter.A4", Qt.MPenStyle)
        print(f"{QFrame.Box}", self.Box)  # self.Box
        """
    ).replace("\n", "\r\n")
    path.write_bytes(code.encode("utf-8"))

    # By default everything is converted
    proc = convert(code_dir)
    assert "'QFrame.Box' => 'QFrame.Shape.Box' (6)" in proc.stdout
    assert proc.stdout.count("'QPrinter.A4' has no Qt6 equivalent") == 3
    assert proc.stdout.count("Warning:") == 2

    # Line 3 only has enums inside a string
    proc = convert(code_dir, "--partial")
    assert re.findall(r"line:(\d+)", proc.stdout) == ["1", "3", "5", "6"]
    proc = convert(code_dir, "--partial", "--code-only")
    assert re.findall(r"line:(\d+)", proc.stdout) == ["1", "5", "6"]

    proc = convert(code_dir, "--code-only", "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    assert "'QFrame.Box' => 'QFrame.Shape.Box' (2)" in proc.stdout
    assert proc.stdout.count("has no Qt6 equivalent, fix") == 1
    assert "'example.py':5: 'QPrinter.A4' has no Qt6 equivalent" in proc.stdout
    assert proc.stdout.count("Warning:") == 1
    assert "'example.py':5: Warning: 'Qt.PenStyle.MPenStyle'" in proc.stdout
    check = code.replace('"é", QFrame.Box', '"é", QFrame.Shape.Box')
    check = check.replace("{QFrame.Box}", "{QFrame.Shape.Box}")
    check = check.replace("Qt.MPenStyle)", "Qt.PenStyle.MPenStyle)")
    assert path.read_bytes().decode("utf-8") == check

    # Files that can't be parsed are reported and not changed
    code = "print(QFrame.Box"
    path.write_text(code)
    proc = convert(code_dir, "--code-only", "--write")
    assert "Failed to parse example.py" in proc.stderr
    assert "0 enums changed." in proc.stdout
    assert path.read_text() == code


def test_convert_from_python():
    """QtEnumConverter can be used without calling load_enums."""
    path = TEMPDIR / "from_python.py"
    path.write_text("QFrame.Box\nself.Box\n")
    cls = runpy.run_path(str(CODE_PATH))["QtEnumConverter"]
    assert cls().convert_all(path, dry_run=True, partial=True) == 2
    assert cls().convert_all(path, dry_run=False) == 1
    assert path.read_text() == "QFrame.Shape.Box\nself.Box\n"


def test_convert_encoding():
    """Files keep their encoding and are not changed if they can't be decoded."""
    code_dir = TEMPDIR / "encoding"
    code_dir.mkdir()
    coding = "# -*- coding: latin-1 -*-\r\n"
    files = {
        "utf8.py": 'x = "é", QFrame.Box\r\n'.encode("utf-8"),
        "utf8_bom.py": 'x = "é", QFrame.Box\r\n'.encode("utf-8-sig"),
        "latin1.py": f'{coding}x = "é", QFrame.Box\r\n'.encode("latin-1"),
        # Python can't run these: not utf-8 and an encoding that doesn't exist
        "invalid.py": 'x = "é", QFrame.Box\r\n'.encode("latin-1"),
        "unknown.py": b"# -*- coding: nope -*-\r\nx = QFrame.Box\r\n",
    }
    for name, data in files.items():
        (code_dir / name).write_bytes(data)

    proc = convert(code_dir, "--infer", "--write")
    assert proc.returncode == 1, proc.stderr
    assert "3 enums changed." in proc.stdout
    for name, data in files.items():
        if name in ("invalid.py", "unknown.py"):
            assert f"Failed to read {name}" in proc.stderr
        else:
            assert name not in proc.stderr
            data = data.replace(b"QFrame.Box", b"QFrame.Shape.Box")
        assert (code_dir / name).read_bytes() == data, name

    proc = convert(code_dir, "--partial")
    assert proc.returncode == 0, proc.stderr
    assert "Failed to read invalid.py" in proc.stderr


def test_check_failed_files():
    """`--check` doesn't pass if a file couldn't be checked."""
    code_dir = TEMPDIR / "failed_files"
    write_code(code_dir, {"syntax.py": "x = (\n"})
    (code_dir / "encoding.py").write_bytes(b"x = '\xe9'\n")
    summary = "files failed and may still have short enums."
    # A file that fails more than once is only counted once
    for args, count in (
        ([], 1),
        (["--partial"], 1),
        (["--code-only"], 2),
        (["--infer"], 2),
        (["--infer", "--code-only"], 2),
    ):
        proc = convert(code_dir, "--check", *args)
        assert proc.returncode == 1, (args, proc.stderr)
        assert f"{count} {summary}" in proc.stdout


def test_write_read_only():
    """A file that can't be saved doesn't stop the others from being converted."""
    code_dir = TEMPDIR / "read_only"
    code = "QFrame.Box\n"
    write_code(code_dir, {"a.py": code, "b.py": code, "c.py": code})
    path = code_dir / "b.py"
    path.chmod(0o444)
    try:
        proc = convert(code_dir, "--write")
    finally:
        path.chmod(0o666)
    assert proc.returncode == 1, proc.stderr
    assert "Failed to save b.py" in proc.stderr
    assert "2 enums changed.\n1 files failed" in proc.stdout
    for name in ("a.py", "c.py"):
        assert (code_dir / name).read_text() == "QFrame.Shape.Box\n"
    assert path.read_text() == code


def test_convert_similar_names():
    """The "." in an enum name only matches a "."."""
    code_dir = TEMPDIR / "similar_names"
    write_code(code_dir, {"example.py": "QFrame_Box = QFrame.Box\n"})
    proc = convert(code_dir, "--write")
    assert "1 enums changed." in proc.stdout
    code = (code_dir / "example.py").read_text()
    assert code == "QFrame_Box = QFrame.Shape.Box\n"


def test_partial_renamed():
    """`--partial` finds the short names of enums Qt6 renamed."""
    code_dir = TEMPDIR / "partial_renamed"
    write_code(code_dir, {"example.py": "palette.Background\n"})
    proc = convert(code_dir, "--partial")
    assert "for Background\n1 partial enums found." in proc.stdout, proc.stderr


def test_partial_signal():
    """`--partial` ignores signals and slots, enums have the same name."""
    code_dir = TEMPDIR / "partial_signal"
    code = "x = QtCore.Signal(int)\n@QtCore.Slot()\nmethod.Signal\nMyQtCore.Slot\n"
    write_code(code_dir, {"example.py": code})
    proc = convert(code_dir, "--partial")
    assert re.findall(r"line:(\d+)", proc.stdout) == ["3", "4"], proc.stdout


def test_output_encoding():
    """Code the output's encoding doesn't support doesn't raise an error."""
    code_dir = TEMPDIR / "output_encoding"
    code_dir.mkdir()
    path = code_dir / "example.py"
    path.write_bytes("self.Box  # \u65e5\n".encode("utf-8"))
    proc = convert(path, "--partial", "-v", env={"PYTHONIOENCODING": "ascii"})
    assert proc.returncode == 0, proc.stderr
    assert "self.Box  # \\u65e5\n1 partial enums found." in proc.stdout


def test_virtual_environment():
    """Packages installed in a virtual environment are not modified."""
    code_dir = TEMPDIR / "virtual_environment"
    code = "QFrame.Box\n"
    installed = "tools/env/Lib/site-packages/example.py"
    write_code(
        code_dir, {"example.py": code, "tools/env/pyvenv.cfg": "", installed: code}
    )
    proc = convert(code_dir, "--write")
    assert "1 enums changed." in proc.stdout, proc.stderr
    assert (code_dir / "example.py").read_text() == "QFrame.Shape.Box\n"
    assert (code_dir / installed).read_text() == code


def test_target():
    """The target can be a file, invalid arguments are an error."""
    code_dir = TEMPDIR / "target"
    code = "QFrame.Box\nself.Box\n"
    write_code(code_dir, {"example.py": code, "other.py": code})
    path = code_dir / "example.py"
    proc = convert(path, "--partial")
    assert "2 partial enums found." in proc.stdout, proc.stderr
    proc = convert(path, "--write", "--check")
    assert proc.returncode == 1, proc.stderr
    assert "'example.py': Replace 'QFrame.Box'" in proc.stdout
    assert path.read_text() == "QFrame.Shape.Box\nself.Box\n"
    assert (code_dir / "other.py").read_text() == code

    proc = convert(code_dir / "missing", "--check")
    assert proc.returncode == 2
    assert "target doesn't exist" in proc.stderr
    proc = convert("--check")
    assert proc.returncode == 2
    assert "target is required" in proc.stderr

    proc = convert(path, "--partial", "--write")
    assert proc.returncode == 2
    assert "can't be used with --write" in proc.stderr


def test_convert_infer_type_checking():
    """`--infer` doesn't use names only imported for type checking."""
    code_dir = TEMPDIR / "type_checking"
    code = """\
        import typing
        import Qt

        if typing.TYPE_CHECKING:
            from Qt.QtWidgets import QFrame, QLabel
        else:
            QLabel = Qt.QtWidgets.QLabel


        class Frame(Qt.QtWidgets.QFrame):
            def method(self):
                return self.Box


        class Label(Qt.QtWidgets.QLabel):
            def method(self):
                return self.Box
        """
    write_code(code_dir, {"example.py": code})
    proc = convert(code_dir, "--infer", "--write")
    assert "2 enums changed." in proc.stdout, proc.stderr
    # QLabel is defined by the else block so only QFrame is imported
    check = textwrap.dedent(code).replace(
        "import Qt\n\n", "import Qt\nfrom Qt.QtWidgets import QFrame\n\n"
    )
    check = check.replace("self.Box", "QFrame.Shape.Box", 1)
    check = check.replace("self.Box", "QLabel.Shape.Box", 1)
    assert (code_dir / "example.py").read_text() == check


def test_convert_infer_import_package():
    """`--infer` imports from the same Qt.py the code already uses."""
    code_dir = TEMPDIR / "import_package"
    code = "{}\n\n\nclass Frame({}):\n    def method(self):\n        return {}\n"
    # {import code: the import added, None if the code is not changed}
    imports = {
        "from studio.vendor.Qt import QtCore": "from studio.vendor.Qt import QtWidgets",
        "from .vendor.Qt.QtCore import QTimer": (
            "from .vendor.Qt.QtWidgets import QFrame"
        ),
        "import studio.vendor.Qt": "from studio.vendor.Qt.QtWidgets import QFrame",
        # Other bindings are only used if Qt.py isn't
        "import PySide6\nfrom Qt import QtCore": "from Qt import QtWidgets",
        # What to import isn't known, these are reported
        "from PySide6.QtCore import QTimer": None,
        "from PyQt5.Qt import QTimer": None,
        "from studio.vendor import Qt": None,
        "try:\n    import Qt\nexcept ImportError:\n    from .vendor import Qt\n"
        "    import studio.vendor.Qt": None,
    }
    files = {
        f"file_{i}.py": code.format(text, "QFrame", "self.Box")
        for i, text in enumerate(imports)
    }
    write_code(code_dir, files)
    proc = convert(code_dir, "--infer", "--write")
    assert "4 enums changed.\n4 enums need an import" in proc.stdout, proc.stderr
    for i, (text, added) in enumerate(imports.items()):
        report = "'self.Box' => 'QFrame.Shape.Box' needs an import, fix manually"
        lineno = text.count("\n") + 6
        assert (f"'file_{i}.py':{lineno}: {report}" in proc.stdout) == (added is None)
        value = "self.Box"
        if added:
            text = f"{text}\n{added}"
            module = "QtWidgets." if added.endswith("QtWidgets") else ""
            value = f"{module}QFrame.Shape.Box"
        result = (code_dir / f"file_{i}.py").read_text()
        assert result == code.format(text, "QFrame", value)

    # `--check` fails until they are fixed
    proc = convert(code_dir, "--infer", "--check")
    assert proc.returncode == 1, proc.stdout
    assert "0 enums require changes.\n4 enums need an import" in proc.stdout


def test_convert_infer_import_location():
    """`--infer` adds imports where the code still works."""
    code_dir = TEMPDIR / "import_location"
    code_dir.mkdir()
    new = "from Qt.QtWidgets import QFrame\n"
    body = "class Frame(QFrame):\n    pass\n\n\nx = 'é', Frame.Box\n"
    # {filename: (code before the new import, code after it)}
    files = {
        # "#!" must be the first line and the coding comment one of the first two
        "header.py": ("#!/usr/bin/env python\n# coding: latin-1\n", body),
        "blank.py": ("\n# coding: latin-1\n", body),
        # The new import is needed before the last import
        "late.py": (
            "# coding: latin-1\nfrom Qt.QtCore import QTimer\n",
            f"{body}from Qt.QtCore import QObject\n",
        ),
        # The new import uses the line endings of the file
        "crlf.py": ("# coding: latin-1\r\n", body.replace("\n", "\r\n")),
    }
    for name, (before, after) in files.items():
        (code_dir / name).write_bytes(f"{before}{after}".encode("latin-1"))
    proc = convert(code_dir, "--infer", "--write")
    assert "4 enums changed." in proc.stdout, proc.stderr
    for name, (before, after) in files.items():
        after = after.replace("Frame.Box", "QFrame.Shape.Box")
        new = new.replace("\n", "\r\n") if name == "crlf.py" else new
        result = (code_dir / name).read_bytes().decode("latin-1")
        assert result == f"{before}{new}{after}", name


def test_convert_custom_module_imports():
    """`--infer` uses the way a module not in Qt.py is already imported."""
    enums_path = TEMPDIR / "qsci_imports.json"
    enums_path.write_text(
        json.dumps({"PyQt5.Qsci": {"QsciScintilla": {"EolMode": ["EolUnix"]}}})
    )
    # {import code: (base class, expected name of the module)}
    imports = {
        "import PyQt6.Qsci": ("PyQt6.Qsci.QsciScintilla", "PyQt6.Qsci"),
        "import PyQt6.Qsci\nimport PyQt6.QtCore": (
            "PyQt6.Qsci.QsciScintilla",
            "PyQt6.Qsci",
        ),
        "import PyQt6.Qsci as Sci": ("Sci.QsciScintilla", "Sci"),
        "from PyQt6 import Qsci as Sci": ("Sci.QsciScintilla", "Sci"),
        # The name depends on the binding so this is reported but not converted
        "try:\n    import PyQt6.Qsci\nexcept ImportError:\n    import PyQt5.Qsci": (
            "PyQt6.Qsci.QsciScintilla",
            None,
        ),
    }
    code_dir = TEMPDIR / "custom_module_imports"
    code = "{}\n\n\nclass Editor({}):\n    def method(self):\n        return {}\n"
    files = {
        f"file_{i}.py": code.format(text, base, "self.EolUnix")
        for i, (text, (base, _)) in enumerate(imports.items())
    }
    write_code(code_dir, files)
    proc = convert(code_dir, "--infer", "--write", "--enums", enums_path)
    assert proc.returncode == 0, proc.stderr
    assert "Add import" not in proc.stdout
    assert "4 enums changed.\n1 enums need an import" in proc.stdout
    for i, (text, (base, module)) in enumerate(imports.items()):
        value = f"{module}.QsciScintilla.EolMode.EolUnix" if module else "self.EolUnix"
        result = (code_dir / f"file_{i}.py").read_text()
        assert result == code.format(text, base, value)


def test_convert_custom_enums():
    """Convert enums from modules not in Qt.py using `--enums`."""
    enums_path = TEMPDIR / "qsci.json"
    enums_path.write_text(
        json.dumps({"PyQt5.Qsci": {"QsciScintilla": {"EolMode": ["EolUnix"]}}})
    )
    code_dir = TEMPDIR / "custom"
    write_code(
        code_dir,
        {
            "imported.py": """\
                from PyQt5.Qsci import QsciScintilla


                class Editor(QsciScintilla):
                    def method(self):
                        return self.EolUnix, QsciScintilla.EolUnix, self.Box
                """,
            "attribute.py": """\
                from PyQt5 import Qsci


                class Editor(Qsci.QsciScintilla):
                    def method(self):
                        return self.EolUnix
                """,
            "both.py": """\
                try:
                    from PyQt6 import Qsci
                except ImportError:
                    from PyQt5 import Qsci


                class Editor(Qsci.QsciScintilla):
                    def method(self):
                        return self.EolUnix
                """,
            "no_import.py": """\
                from studio.Qsci import Qsci


                class Editor(QsciScintilla):
                    def method(self):
                        return self.EolUnix
                """,
        },
    )

    proc = convert(code_dir, "--infer", "--write", "--enums", enums_path)
    assert proc.returncode == 0, proc.stderr
    assert "5 enums changed." in proc.stdout
    # QsciScintilla is already imported so no import is added. `self.Box` isn't
    # a QsciScintilla enum so it's left alone.
    assert (code_dir / "imported.py").read_text() == textwrap.dedent(
        """\
        from PyQt5.Qsci import QsciScintilla


        class Editor(QsciScintilla):
            def method(self):
                return QsciScintilla.EolMode.EolUnix, QsciScintilla.EolMode.EolUnix, self.Box
        """
    )
    # The module is already imported so no import is added
    assert (code_dir / "attribute.py").read_text() == textwrap.dedent(
        """\
        from PyQt5 import Qsci


        class Editor(Qsci.QsciScintilla):
            def method(self):
                return Qsci.QsciScintilla.EolMode.EolUnix
        """
    )
    # Even if it's from another binding than the enums json
    assert (code_dir / "both.py").read_text() == textwrap.dedent(
        """\
        try:
            from PyQt6 import Qsci
        except ImportError:
            from PyQt5 import Qsci


        class Editor(Qsci.QsciScintilla):
            def method(self):
                return Qsci.QsciScintilla.EolMode.EolUnix
        """
    )
    # Otherwise the module's import path is used to import the class. This `Qsci`
    # is a class with the same name as its module, not the Qsci module.
    assert (code_dir / "no_import.py").read_text() == textwrap.dedent(
        """\
        from studio.Qsci import Qsci
        from PyQt5.Qsci import QsciScintilla


        class Editor(QsciScintilla):
            def method(self):
                return QsciScintilla.EolMode.EolUnix
        """
    )

    # Without --enums the custom enums are not converted
    assert "QsciScintilla.EolUnix" not in show("map")
    proc = convert("--show", "map", "--enums", enums_path)
    data = json.loads(proc.stdout)
    assert data["QsciScintilla.EolUnix"] == "QsciScintilla.EolMode.EolUnix"


def test_generate_module():
    """Generate the `--enums` json for modules not in Qt.py using `--generate-module`.

    The fake modules use python enums laid out like PyQt's. In qt5 the enum
    values are also accessible from the class. In qt6 they aren't and the
    `Old` alias was removed, `Removed` and `Mode` don't have an equivalent. The
    values were renumbered, so `EolMac` has the value `Old` used to have.
    """
    module_dir = TEMPDIR / "generate_module"
    write_code(
        module_dir,
        {
            "fake_qt5.py": """\
                import enum


                class Editor:
                    class EolMode(enum.IntEnum):
                        EolUnix = 2
                        Old = 2
                        EolMac = 3
                        Removed = 4

                    class Mode(enum.IntEnum):
                        Insert = 0

                    EolUnix = EolMode.EolUnix
                    Old = EolMode.Old
                    Removed = EolMode.Removed
                    Insert = Mode.Insert
                    EolMac = EolMode.EolMac
                    # Not an EolMode member, like QSysInfo.WindowsVersion
                    Current = EolMode.EolMac
                    # Plain ints like QScintilla's lexer styles aren't enums
                    Comment = 1


                # Classes from Qt6 bindings don't have the short form
                class Connection:
                    class State(enum.Enum):
                        Invalid = 0
                        Ready = 1

                    class Mode(enum.Enum):
                        Invalid = 0
                        Direct = 1
                """,
            "fake_qt6.py": """\
                import enum


                class Editor:
                    class EolMode(enum.IntEnum):
                        EolMac = 2
                        EolUnix = 5
                """,
        },
    )
    enums_path = module_dir / "enums.json"
    args = ["--generate", enums_path, "--generate-module", "fake_qt5"]
    proc = convert(*args, "--generate-qt6-module", "fake_qt6", cwd=module_dir)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(enums_path.read_text()) == {
        "BINDING_INFO": "fake_qt5, fake_qt6",
        "fake_qt5": {
            # `Connection.Invalid` is in both enums so it's skipped
            "Connection": {"Mode": ["Direct"], "State": ["Ready"]},
            "Editor": {
                "EolMode": ["EolMac", "EolUnix", "Old=EolUnix", "Removed="],
                "Mode": ["Insert="],
            },
        },
    }


def test_convert_infer():
    """Test using astroid to convert enums accessed from instances."""
    code_dir = TEMPDIR / "infer"
    write_code(
        code_dir,
        {
            "style_a.py": """\
                from Qt import QtCore


                class Tree(QtWidgets.QTreeWidget):
                    def method(self):
                        return self.Box
                """,
            "style_b.py": """\
                from Qt.QtCore import QObject


                class Frame(QFrame):
                    def method(self):
                        return self.Box, self.widget().Box


                class Own(QFrame):
                    Box = 5

                    def method(self):
                        return self.Box


                class Other:
                    def method(self):
                        return self.Box
                """,
            "module_imported.py": """\
                from Qt import QtWidgets


                class Frame(QtWidgets.QFrame):
                    def method(self):
                        return self.Box
                """,
            "no_imports.py": """\
                class Frame(QFrame):
                    def method(self):
                        return self.Box


                widget = QFrame()
                print(widget.Box)
                """,
        },
    )

    proc = convert(code_dir, "--infer", "--write")
    assert proc.returncode == 0, proc.stderr
    assert "4 enums changed." in proc.stdout

    # The module is already imported so no import is added
    assert (code_dir / "module_imported.py").read_text() == textwrap.dedent(
        """\
        from Qt import QtWidgets


        class Frame(QtWidgets.QFrame):
            def method(self):
                return QtWidgets.QFrame.Shape.Box
        """
    )
    # Known gap: astroid can't infer the class of instances created from
    # Qt.py classes, so `widget.Box` is left for the --partial check.
    assert (code_dir / "no_imports.py").read_text() == textwrap.dedent(
        """\
        from Qt.QtWidgets import QFrame
        class Frame(QFrame):
            def method(self):
                return QFrame.Shape.Box


        widget = QFrame()
        print(widget.Box)
        """
    )
    assert (code_dir / "style_a.py").read_text() == textwrap.dedent(
        """\
        from Qt import QtCore
        from Qt import QtWidgets


        class Tree(QtWidgets.QTreeWidget):
            def method(self):
                return QtWidgets.QTreeWidget.Shape.Box
        """
    )
    # Only the Qt class attribute is converted. Function calls, user
    # defined attributes and non-Qt classes are left alone.
    assert (
        (code_dir / "style_b.py")
        .read_text()
        .startswith(
            textwrap.dedent(
                """\
            from Qt.QtCore import QObject
            from Qt.QtWidgets import QFrame


            class Frame(QFrame):
                def method(self):
                    return QFrame.Shape.Box, self.widget().Box


            class Own(QFrame):
                Box = 5

                def method(self):
                    return self.Box
            """
            )
        )
    )
