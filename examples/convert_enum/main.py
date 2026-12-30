"""Tests that the examples work with the current Qt binding once converted.

A copy of this folder is converted, the example files are not modified. Requires
python 3.9 or newer and astroid, see README.md for how to install it. Run this from
the root of the repo:
    python -m nose2 --verbose examples.convert_enum.main
"""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from Qt import QtGui, QtWidgets, __binding__

EXAMPLES = Path(__file__).resolve().parent
CONVERTER = EXAMPLES.parent.parent / "src" / "Qt_convert_enum.py"

# Set by setUpModule. A temp dir and the converted copy of this folder inside it
TEMPDIR = Path()
CONVERTED = Path()
APP = None


def convert(*args):
    """Run Qt_convert_enum.py on the copied examples and return its output."""
    cmd = [sys.executable, str(CONVERTER), str(CONVERTED), "--code-only", "--infer"]
    cmd.extend(["--enums", str(CONVERTED / "qsci.json")])
    cmd.extend(args)
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        universal_newlines=True,
    )
    # failed_file.py can't be read, so `--write` returns 1
    assert proc.returncode == int("--write" in args), proc.stdout
    return proc.stdout


def load(directory, name):
    """Import and return the example called name from directory."""
    spec = importlib.util.spec_from_file_location(name, str(directory / f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setUpModule():
    global TEMPDIR, CONVERTED, APP
    APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    TEMPDIR = Path(tempfile.mkdtemp())
    CONVERTED = TEMPDIR / "convert_enum"
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(str(EXAMPLES), str(CONVERTED), ignore=ignore)
    print(convert("--write"))


def tearDownModule():
    shutil.rmtree(str(TEMPDIR))


def test_everything_converted():
    """Converting a second time doesn't find anything to change"""
    output = convert()
    assert "Replace" not in output, output
    assert "Add import" not in output, output


def test_unknown_import():
    """Enums are reported if it's not clear what to import"""
    msg = "'self.Box' => 'QFrame.Shape.Box' needs an import, fix manually"
    assert f"'unknown_import.py':17: {msg}" in convert()

    # Adding the import lets it be converted
    path = CONVERTED / "unknown_import.py"
    code = path.read_text()
    new_import = "import PySide6.QtWidgets\nfrom PySide6.QtWidgets import QFrame\n"
    path.write_text(code.replace("import PySide6.QtWidgets\n", new_import))
    try:
        assert "'self.Box' => 'QFrame.Shape.Box'\n" in convert()
    finally:
        path.write_text(code)


def test_failed_file():
    """Files that can't be checked are reported and make --check fail"""
    cmd = [sys.executable, str(CONVERTER), str(CONVERTED / "failed_file.py")]
    proc = subprocess.run(
        [*cmd, "--check"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        universal_newlines=True,
    )
    assert proc.returncode == 1, proc.stdout
    assert "Failed to read failed_file.py" in proc.stdout
    assert "1 files failed" in proc.stdout


def test_add_imports():
    """The imports added by --infer work"""
    shape = QtWidgets.QFrame.Shape.Box
    for name in ("add_class_import", "add_module_import"):
        frame = load(CONVERTED, name).Frame()
        frame.setup()
        assert frame.frameShape() == shape, name

    tree = load(CONVERTED, "add_class_import").Tree()
    tree.setup()
    mode = QtWidgets.QTreeView.SelectionMode.ExtendedSelection
    assert tree.selectionMode() == mode


def test_example():
    """The converted enums in example.py work"""
    example = load(CONVERTED, "example")

    class Event:
        def button(self):
            return None

    label = QtWidgets.QLabel()
    palette = QtGui.QPalette()
    color = example.converted(label, Event(), palette)
    assert color == palette.color(QtGui.QPalette.ColorRole.Window)
    assert label.frameShape() == QtWidgets.QFrame.Shape.Box

    frame = example.Frame()
    frame.setup()
    assert frame.frameShape() == QtWidgets.QFrame.Shape.Box
    assert frame.frameShadow() == QtWidgets.QFrame.Shadow.Raised

    shape = QtWidgets.QFrame.Shape
    # Plain is defined by SubFrame, so it's not converted
    assert example.SubFrame().setup() == (shape.HLine, "plain")
    assert example.instances() == (shape.VLine, shape.StyledPanel)
    assert example.comments_and_strings()


def test_original():
    """The examples need to be converted to work in Qt6"""
    frame = load(EXAMPLES, "add_module_import").Frame()
    try:
        frame.setup()
    except AttributeError:
        assert __binding__ in ("PySide6", "PyQt6")
    else:
        assert __binding__ in ("PySide2", "PyQt5")
