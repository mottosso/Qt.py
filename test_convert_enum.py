"""End to end tests of Qt_convert_enum.py

Requires PySide2, run using `tox -e convert`.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from subprocess import check_output as subprocess_check_output
from subprocess import run as subprocess_run

REPO_ROOT = Path(__file__).parent

self = sys.modules[__name__]


def setUpModule():
    self.tempdir = Path(tempfile.mkdtemp())


def tearDownModule():
    shutil.rmtree(self.tempdir)


def binding(binding):
    return os.getenv("QT_PREFERRED_BINDING") == binding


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
)
enum_check = enum_check.format(slash=os.sep)


if binding("PySide2"):

    def test_convert_enum():
        """Test the output of running Qt_convert_enum.py."""

        code_path = REPO_ROOT / "src" / "Qt_convert_enum.py"
        old_code_dir = self.tempdir / "enum_convert"
        api_dir = old_code_dir / "api"
        init_file = old_code_dir / "__init__.py"
        example_file = api_dir / "example.py"
        api_dir.mkdir(parents=True)

        # Test the dry run mode text output
        with init_file.open("w") as fle:
            fle.write(enum_file_1)

        with open(example_file, "w") as fle:
            fle.write(enum_file_2)

        cmd = [sys.executable, code_path, old_code_dir]
        output = subprocess_check_output(cmd, cwd=self.tempdir, universal_newlines=True)

        assert enum_check in output

        # Check using the "--check" command outputs the same text but uses
        # the return code for the number of enums being changed.
        try:
            output = subprocess_check_output(
                cmd + ["--check"], cwd=self.tempdir, universal_newlines=True
            )
        except subprocess.CalledProcessError as error:
            assert error.returncode == 6
            assert error.stdout == output
            # The number of changes are added to the end of the output
            assert "6 enums require changes." in output

        # Test actually updating the files.
        cmd.append("--write")
        output = subprocess_check_output(cmd, cwd=self.tempdir, universal_newlines=True)
        assert enum_check in output

        # "--check" is respected in --write mode
        try:
            output = subprocess_check_output(
                cmd + ["--check"], cwd=self.tempdir, universal_newlines=True
            )
        except subprocess.CalledProcessError as error:
            assert error.returncode == 6
            assert error.stdout == output
            # The number of changes are added to the end of the output
            assert "6 enums changed." in output

        check = enum_file_1.replace("WindowActive", "WindowState.WindowActive")
        name_re = re.compile(r"(?<!self)\.Box")
        check = name_re.sub(".Shape.Box", check)
        with init_file.open() as fle:
            assert fle.read() == check

        check = enum_file_2.replace("CC_ComboBox", "ComplexControl.CC_ComboBox")
        check = name_re.sub(".Shape.Box", check)
        with open(example_file) as fle:
            assert fle.read() == check

        # Check using `--partial`
        output = subprocess_check_output(
            cmd + ["--partial", "-v"], cwd=self.tempdir, universal_newlines=True
        )
        check = textwrap.dedent(
            """\
            File: "__init__.py", line:7, for Box
                self.Box
            File: "api{slash}example.py", line:4, for Box
                print(self.Box)
            2 partial enums found.
            """
        ).format(slash=os.sep)
        assert output == check

    def test_convert_enum_map():
        """Test enum map generation for conversion from short to long enums"""
        code_path = REPO_ROOT / "src" / "Qt_convert_enum.py"
        cmd = [sys.executable, code_path, "--show", "map"]
        proc = subprocess_run(
            cmd,
            stdout=subprocess.PIPE,
            check=True,
            stderr=subprocess.DEVNULL,
            cwd=self.tempdir,
            universal_newlines=True,
        )

        data = json.loads(proc.stdout)
        assert data["Qt.WindowActive"] == "Qt.WindowState.WindowActive"
        assert data["QAbstractItemView.Box"] == "QAbstractItemView.Shape.Box"
        assert data["QFrame.Box"] == "QFrame.Shape.Box"
        assert data["QTreeWidget.Box"] == "QTreeWidget.Shape.Box"
        assert data["QFrame.Box"] == "QFrame.Shape.Box"
        assert data["QStyle.CC_ComboBox"] == "QStyle.ComplexControl.CC_ComboBox"

    def test_convert_enum_modules():
        """Test enum map generation modules data structure"""
        code_path = REPO_ROOT / "src" / "Qt_convert_enum.py"
        cmd = [sys.executable, code_path, "--show", "modules"]
        proc = subprocess_run(
            cmd,
            stdout=subprocess.PIPE,
            check=True,
            stderr=subprocess.DEVNULL,
            cwd=self.tempdir,
            universal_newlines=True,
        )

        data = json.loads(proc.stdout)
        assert data["QtCore"]["Qt.WindowActive"] == ["Qt.WindowState.WindowActive"]
        assert data["QtWidgets"]["QAbstractItemView.Box"] == [
            "QAbstractItemView.Shape.Box"
        ]
        assert data["QtWidgets"]["QFrame.Box"] == ["QFrame.Shape.Box"]
        assert data["QtWidgets"]["QTreeWidget.Box"] == ["QTreeWidget.Shape.Box"]
        assert data["QtWidgets"]["QFrame.Box"] == ["QFrame.Shape.Box"]
        assert data["QtWidgets"]["QStyle.CC_ComboBox"] == [
            "QStyle.ComplexControl.CC_ComboBox"
        ]
