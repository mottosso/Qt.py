"""Tool to convert short form Qt enums to fully qualified enums in python code.

Qt6 bindings require fully qualified enums like `QFrame.Shape.Box` instead of
the short form `QFrame.Box`. This script scans a directory of .py files and
converts any uses of the short form into the fully qualified enum. No Qt binding
is required to convert code, the enum mapping is baked into ENUM_DATA. It requires
python 3.9 or newer, but this can be a different python than the code uses.

Usage
-----
Show how many times a given short enum will be replaced for each file:
    python3 Qt_convert_enum.py /path/to/source/code

Add the `--write` argument to actually modify the files. This does not make
backups of the files changed. Add `--check` to make the return code 1 if any enums
were/require changing.

Some short enums have no Qt6 equivalent, like `Qt.WA_MacNoShadow`. These are
reported with their line number but not converted, they need to be fixed manually.
If Qt6 moved the enum the report suggests what to use instead, see MOVED_ENUMS.

A few enums are converted to names PySide6 has but PyQt6 doesn't. A warning is
shown for these when they are converted, see PYQT6_MISSING.

Only enums accessed from a Qt class name like `QFrame.Box` are converted. Add
`--partial` to report other possible uses like `self.Box` that need fixing.

Comments and strings are also converted. Add `--code-only` to skip them. f-strings
are not skipped as they can contain code.

Add the `--infer` argument to also use astroid's type inference to convert
enums accessed from instances or subclasses of Qt classes, for example
`self.Box` inside a `QFrame` subclass becomes `QFrame.Shape.Box`. Any imports
needed by the replacement are added. If it's not clear what to import, the enum is
reported but not converted. Requires `pip install Qt.py[convert]`.

Use `--show map` to print every short enum and the fully qualified enum it is
converted to.

Add `--enums PATH` to also convert enums from modules not in Qt.py, like
QScintilla's `QsciScintilla.EolUnix`. The json uses the ENUM_DATA format:
    {"PyQt5.Qsci": {"QsciScintilla": {"EolMode": ["EolMac", "EolUnix"]}}}
Use the module's import path, `--infer` uses it to add any imports needed. If the
module is already imported that is used instead, even from another binding.
Generate it with the module and optionally its Qt6 version installed:
    python3 Qt_convert_enum.py --generate qsci.json \
        --generate-module PyQt5.Qsci --generate-qt6-module PyQt6.Qsci
Modules only built for Qt6 don't have short enums, their Qt5 short names are
generated from each enum's members. Names in more than one enum of the same
class are skipped as it's unknown which enum Qt5 used.

How the enum mapping is generated
---------------------------------
The short enums are found by inspecting every class in Qt.py's common members
using PySide2 (QT5_BINDING). Each short enum `Class.Value` is mapped to
`Class.Enum.Value` using the enum it belongs to. Attributes that hold an enum
value but aren't an enum member are skipped, like `QSysInfo.WindowsVersion`
which is the version of Windows running the script.

Qt6 removed some short enums that were only deprecated aliases in Qt5, like
`Qt.MidButton` which is an alias of `Qt.MiddleButton`. In PySide2 both
`Qt.MouseButton.MidButton` and `Qt.MouseButton.MiddleButton` exist, but PySide6
(QT6_BINDING) only has `Qt.MouseButton.MiddleButton`. For each name PySide6
doesn't have, the other names with the same value in PySide2 are its aliases. The
one PySide6 still has is used, so `Qt.MidButton` is converted to
`Qt.MouseButton.MiddleButton`. Because PySide2 must have the alias, the
converted code still works in PySide2.

PySide6's values are not used to find the Qt6 name. Qt6 renumbered some enums,
for example PySide2's value for `QLocale.Tokelau` is `QLocale.Slovenia` in
PySide6, and renaming it to `Slovenia` would silently change the code's behavior.
Its alias `QLocale.TokelauCountry` is used instead.
Names without a matching alias are recorded as having no Qt6 equivalent. That
includes enums Qt6 moved or renamed like `QPrinter.PageSize`, as PySide2 may not
have the new name or the code using it may also need to change. Classes Qt6 moved
to another module are found using Qt.py's misplaced members. If a class still isn't
found in PySide6 it can't be checked, so its values keep their PySide2 name.

The converted names are checked against PySide2 and PySide6. They may not exist
in PyQt5 or PyQt6, but except for PYQT6_MISSING their short form doesn't exist in
PyQt5 either. For example PyQt doesn't have `Qt.WA_DropSiteRegistered` or its
alias `Qt.WA_ForceAcceptDrops`, so both are converted to
`Qt.WidgetAttribute.WA_DropSiteRegistered` which works in PySide2 and PySide6.

Updating the enum mapping
-------------------------
ENUM_DATA is the json saved by `--generate` compressed with zlib and base85
encoded. It's stored as {module: {class: {enum: [names]}}}, names renamed for
Qt6 are stored as `name=qt6_name` like `MidButton=MiddleButton`. Names without a
Qt6 equivalent are stored as `name=` like `WA_MacNoShadow=`, or with the full name
to suggest if Qt6 moved it like `A4=QPageSize.PageSizeId.A4`. Generating it
requires PySide2 and PySide6 installed in the same python, the tox env
`membership-enums` generates `.members/enums.json`.

Some enums only exist on one platform, like `QSettings.Registry32Format` on
Windows. ENUM_DATA includes the enums of all of them, so don't update it from a
locally generated file. The `enums-merge` GitHub job merges the enums generated on
Windows, macOS and Linux and fails if ENUM_DATA doesn't match. Download its `enums`
artifact and update ENUM_DATA with:
    python3 Qt_convert_enum.py --bake enums.json

Note: This file can be omitted when vendoring Qt.py.
"""

import argparse
import base64
import enum
import importlib
import io
import json
import os
import re
import sys
import tokenize
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    import astroid
    from astroid import bases, nodes
except ImportError:
    astroid = None


# Enums Qt6 moved or renamed: {old enum: (new module, new enum, suggestion)}. Code
# using these can't be converted by only changing the name, so the suggestion is
# added to the report. "{}" is replaced with the new name. `--generate` only
# suggests names that exist in Qt6.
_PDF_PAGE_SIZE = "QPageSize({}), PySide2's QPdfWriter only accepts the old enum"
MOVED_ENUMS = {
    "QLibraryInfo.LibraryLocation": (
        "QtCore",
        "QLibraryInfo.LibraryPath",
        "{}, Qt6 only",
    ),
    "QLineF.IntersectType": (
        "QtCore",
        "QLineF.IntersectionType",
        "{}, Qt6 only",
    ),
    "QPagedPaintDevice.PageSize": ("QtGui", "QPageSize.PageSizeId", _PDF_PAGE_SIZE),
    "QPdfWriter.PageSize": ("QtGui", "QPageSize.PageSizeId", _PDF_PAGE_SIZE),
    "QPrinter.Orientation": (
        "QtGui",
        "QPageLayout.Orientation",
        "{} with setPageOrientation()",
    ),
    "QPrinter.PageSize": ("QtGui", "QPageSize.PageSizeId", "QPageSize({})"),
}


# Enums that work in PyQt5 and PySide6 but don't exist in PyQt6. They are still
# converted, but show a warning. {"Enum.name": what PyQt6 code should do instead},
# the class is omitted as subclasses inherit these. test_convert_enum_bindings
# checks this matches PyQt6.
_HIGH_DPI = "Qt6 always enables high DPI scaling, only use it in Qt5"
_MEMORY_MAP = "PyQt6 names the enum MemoryMapFlag"
_COLOR_SPACE = "use QColorSpace"
PYQT6_MISSING = {
    "ApplicationAttribute.AA_DisableHighDpiScaling": _HIGH_DPI,
    "ApplicationAttribute.AA_EnableHighDpiScaling": _HIGH_DPI,
    "ApplicationAttribute.AA_UseHighDpiPixmaps": _HIGH_DPI,
    "ColorSpace.DefaultColorSpace": _COLOR_SPACE,
    "ColorSpace.sRGBColorSpace": _COLOR_SPACE,
    "DockWidgetArea.DockWidgetArea_Mask": "use AllDockWidgetAreas",
    "MatchOption.AnchoredMatchOption": "use AnchorAtOffsetMatchOption",
    "MemoryMapFlags.MapPrivateOption": _MEMORY_MAP,
    "MemoryMapFlags.NoOptions": _MEMORY_MAP,
    "PenCapStyle.MPenCapStyle": "",
    "PenStyle.MPenStyle": "",
    "ProcessEventsFlag.X11ExcludeTimers": "",
    "Property.FontFamily": "use FontFamilies or OldFontFamily",
    "ToolBarArea.ToolBarArea_Mask": "use AllToolBarAreas",
}


@dataclass
class Replacement:
    """A single line text replacement in python code.

    Columns are utf-8 byte offsets to match the `col_offset` of ast nodes. Use
    the same start and end column with an empty search to insert text.
    """

    lineno: int
    start_col: int
    end_col: int
    search: str
    rep: str


def split_code(content: str) -> list:
    """Split python code into a list of `(text, is_code)`.

    is_code is False for comments and strings. f-strings are treated as code as
    they can contain it, and python can't tokenize their contents before 3.12.
    Joining each text returns the original content.

    Raises tokenize.TokenError or SyntaxError if content isn't valid python.
    """
    # Only split on "\n", like apply_replacements
    lines = re.findall(r"[^\n]*\n|[^\n]+$", content)
    # The index in content that each line starts at
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line))

    ret = []
    end = 0
    line_iter = iter(lines)
    for token in tokenize.generate_tokens(lambda: next(line_iter, "")):
        if token.type == tokenize.STRING:
            # The prefix is the text before the quote: `rb"text"` -> "rb"
            if "f" in re.split("['\"]", token.string)[0].lower():
                continue
        elif token.type != tokenize.COMMENT:
            continue
        token_start = line_starts[token.start[0] - 1] + token.start[1]
        ret.append((content[end:token_start], True))
        end = line_starts[token.end[0] - 1] + token.end[1]
        ret.append((content[token_start:end], False))
    ret.append((content[end:], True))
    return ret


def apply_replacements(content: str, replacements: list) -> str:
    """Return content with all Replacements applied."""
    # Unlike str.splitlines, only split on "\n" so line numbers match astroid's.
    # Each line keeps its "\n", the last line may not have one: "a\nb" -> ["a\n", "b"]
    lines = re.findall(r"[^\n]*\n|[^\n]+$", content)
    # Apply from the end of the file so the location of the remaining
    # replacements are not changed. On the same column replace before insert.
    replacements = sorted(
        replacements, key=lambda r: (r.lineno, r.start_col, r.end_col), reverse=True
    )
    for rep in replacements:
        index = rep.lineno - 1
        if index >= len(lines):
            # Inserting text after the end of the file
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.extend([""] * (index - len(lines) + 1))
        line = lines[index].encode("utf-8")
        found = line[rep.start_col : rep.end_col].decode("utf-8")
        if found != rep.search:
            raise ValueError(
                f"Line {rep.lineno}: expected {rep.search!r} but found {found!r}"
            )
        line = line[: rep.start_col] + rep.rep.encode("utf-8") + line[rep.end_col :]
        lines[index] = line.decode("utf-8")
    return "".join(lines)


def qt_for_binding(binding):
    """Import Qt module with the requested binding."""
    os.environ["QT_PREFERRED_BINDING"] = binding
    if "QT_PREFERRED_BINDING_JSON" in os.environ:
        del os.environ["QT_PREFERRED_BINDING_JSON"]
    # To be able to capture stdout as json data we don't want Qt.py to
    # print to stdout, disable verbose mode.
    if "QT_VERBOSE" in os.environ:
        del os.environ["QT_VERBOSE"]

    import Qt

    return Qt


class QtEnumConverter:
    DEFAULT_IGNORED = ".tox,.eggs,build,dist"
    # The Qt binding providing the short enums to convert
    QT5_BINDING = "PySide2"
    # The Qt binding the converted enum names must exist in
    QT6_BINDING = "PySide6"

    def __init__(
        self,
        verbosity=0,
        ignored: str = DEFAULT_IGNORED,
        infer=False,
        code_only=False,
    ):
        if infer and astroid is None:
            raise RuntimeError("astroid must be installed to use infer.")
        self.ignored = ignored.split(",")
        self.infer = infer
        # Skip enums in comments and strings
        self.code_only = code_only
        # Qt.py using QT5_BINDING and the QT6_BINDING package, only imported when
        # generating the enum mapping
        self.qt5 = None
        self.qt6 = None
        self.binding_info = ""
        self.modules_not_loaded = set()
        self.verbosity = verbosity

        # The mapping of short to fully qualified enum names. Used to
        # update python scripts.
        self.enum_map: dict[str, str] = {}
        self.partial_enum: Optional[re.Pattern] = None
        # Module level view of all the enums also used to check for naming
        # conflicts where the short name maps to multiple long names.
        self.enum_module: dict[str, dict[str, list[str]]] = {}
        # Maps each short enum name to the Qt module it belongs to. Used to
        # add imports when inferring enums.
        self.enum_module_names: dict[str, str] = {}
        # Just the enum value names, used to quickly skip unrelated attributes.
        self.enum_names: set[str] = set()
        # Short enum names that don't have a Qt6 equivalent. These are reported
        # instead of being converted to the name in enum_map. The value is the
        # full name of the enum Qt6 moved it to, or an empty string:
        # {"QPrinter.A4": "QPageSize.PageSizeId.A4", "Qt.WA_MacNoShadow": ""}
        self.no_qt6: dict[str, str] = {}
        # The number of uses of no_qt6 enums found when converting files
        self.manual_fixes = 0
        # The number of enums not converted because it's unknown what to import
        self.import_fixes = 0
        # Files that were not fully checked or saved because of an error
        self.failed: set[Path] = set()
        # The number of enums converted to names in PYQT6_MISSING
        self.pyqt6_warnings = 0

    def enums_for_class(self, cls, module_name=None, qt6_module=None):
        """Include enums for a specific class.

        module_name defaults to the Qt module of cls, qt6_module defaults to
        that module in QT6_BINDING.
        """
        # "PySide2.QtWidgets" -> "QtWidgets"
        module_name = module_name or cls.__module__.split(".")[-1]
        if qt6_module is None:
            qt6_module = getattr(self.qt6, module_name, None)
        qt6_cls = getattr(qt6_module, cls.__name__, None)
        if qt6_cls is None and self.qt6 is not None:
            qt6_cls = self.moved_class(cls.__name__)

        # The enums each python enum member name is in, see below
        qt6_members: dict[str, list[str]] = {}
        for name in dir(cls):
            # sip raises AttributeError for instance attributes
            obj = getattr(cls, name, None)
            if isinstance(obj, enum.EnumMeta) and obj.__name__ == name:
                # Qt6 bindings use python enums that don't have the short form
                # `Cls.Value` Qt5 had, generate it from the enum's members.
                for value_name in obj.__members__:
                    qt6_members.setdefault(value_name, []).append(name)
                continue
            # The type of an enum value is its enum, accessible from cls. For
            # `QTreeWidget.Box` it's `QFrame.Shape` -> "Shape".
            enum_type = type(obj)
            enum_name = enum_type.__name__
            if getattr(cls, enum_name, None) is not enum_type:
                continue
            # Skip values that aren't enum members like `QSysInfo.WindowsVersion`
            # which is the running Windows version `QSysInfo.WinVersion.WV_WINDOWS10`
            if getattr(enum_type, name, None) != obj:
                continue
            qt6_name = self.qt6_name(qt6_cls, cls, enum_name, name, obj)
            self.add_enum(module_name, cls.__name__, enum_name, name, qt6_name)

        for name, enum_names in qt6_members.items():
            # Skip short forms that exist, they were added above, and names in
            # multiple enums of cls as it's unknown which one Qt5 used.
            if len(enum_names) == 1 and not hasattr(cls, name):
                self.add_enum(module_name, cls.__name__, enum_names[0], name)

    def moved_class(self, cls_name):
        """Returns a class QT6_BINDING moved to another module or None.

        For example `QtSvg.QGraphicsSvgItem` moved to `QtSvgWidgets`.
        """
        for source in self.qt5._misplaced_members[self.QT6_BINDING]:
            # "QtSvgWidgets.QGraphicsSvgItem" -> "QtSvgWidgets", "QGraphicsSvgItem"
            module_name, _, name = source.rpartition(".")
            if name == cls_name:
                module = importlib.import_module(f"{self.QT6_BINDING}.{module_name}")
                return getattr(module, cls_name, None)
        return None

    def qt6_name(self, qt6_cls, cls, enum_name, name, value):
        """Returns the name of value in qt6_cls, the QT6_BINDING version of cls.

        This is name unless QT6_BINDING removed it, like the `Qt.MidButton`
        alias of `Qt.MiddleButton`. Then it's the alias QT6_BINDING still has.
        Only QT5_BINDING's values are compared to find aliases, Qt6 renumbered
        some enums like `QLocale.Country`.

        If there is no QT6_BINDING equivalent, returns the full name of the enum
        it moved to like `QPageSize.PageSizeId.A4` or an empty string.
        """
        if qt6_cls is None:
            # Unable to check if the enum exists
            return name
        qt6_enum = getattr(qt6_cls, enum_name, None)
        if qt6_enum is None:
            return self.moved_name(cls, enum_name, name)
        if hasattr(qt6_enum, name):
            return name
        for alias in dir(cls):
            obj = getattr(cls, alias, None)
            if type(obj) is type(value) and obj == value and hasattr(qt6_enum, alias):
                return alias
        return self.moved_name(cls, enum_name, name)

    def moved_name(self, cls, enum_name, name):
        """Returns the full name in QT6_BINDING of an enum in MOVED_ENUMS.

        Returns an empty string if it wasn't moved or name no longer exists.
        """
        moved = MOVED_ENUMS.get(f"{cls.__name__}.{enum_name}")
        if moved is None or self.qt6 is None:
            return ""
        module_name, new_enum, _ = moved
        obj = importlib.import_module(f"{self.QT6_BINDING}.{module_name}")
        # A missing class or enum raises an error, MOVED_ENUMS needs to be updated
        for attr in new_enum.split("."):
            obj = getattr(obj, attr)
        return f"{new_enum}.{name}" if hasattr(obj, name) else ""

    def suggestion(self, short_name) -> str:
        """Returns what to use instead of a no_qt6 enum, empty if unknown."""
        new_name = self.no_qt6[short_name]
        if not new_name:
            return ""
        # "QPrinter.PageSize.A4" -> "QPrinter.PageSize"
        old_enum = self.enum_map[short_name].rpartition(".")[0]
        template = MOVED_ENUMS[old_enum][2] if old_enum in MOVED_ENUMS else "{}"
        return template.format(new_name)

    def add_enum(self, module_name, cls_name, enum_name, name, qt6_name=None):
        """Record that `cls_name.name` should become `cls_name.enum_name.qt6_name`.

        qt6_name defaults to name. If it's an empty string or the full name of
        another enum like `QPageSize.PageSizeId.A4` there is no Qt6 equivalent,
        so uses of the enum are reported but not converted.
        """
        moved_name = None
        if qt6_name is not None and (not qt6_name or "." in qt6_name):
            moved_name, qt6_name = qt6_name, None
        short_name = f"{cls_name}.{name}"
        full_name = f"{cls_name}.{enum_name}.{qt6_name or name}"
        self.enum_map[short_name] = full_name
        # Like enum_map the last enum added is used
        if moved_name is None:
            self.no_qt6.pop(short_name, None)
        else:
            self.no_qt6[short_name] = moved_name
        self.enum_module.setdefault(module_name, {}).setdefault(short_name, []).append(
            full_name
        )
        self.enum_module_names[short_name] = module_name
        self.enum_names.add(name)

    def enums_for_module(self, module, module_name=None, qt6_module=None):
        """Include enums for all classes in this module."""
        for cls_name in dir(module):
            cls = getattr(module, cls_name)
            if isinstance(cls, type):
                self.enums_for_class(cls, module_name, qt6_module)

    def enums_for_module_path(self, module_path, qt6_module_path=None):
        """Include enums for a module not in Qt.py like "PyQt5.Qsci".

        Optionally its Qt6 version like "PyQt6.Qsci" is used to find the Qt6
        names of aliases. The enums are stored under module_path so `--infer`
        can import from it.
        """
        try:
            # Compiled Qt modules may need the Qt binding's libraries loaded first
            importlib.import_module("Qt.QtCore")
        except ImportError:
            pass
        module = importlib.import_module(module_path)
        qt6_module = None
        if qt6_module_path:
            qt6_module = importlib.import_module(qt6_module_path)
        self.enums_for_module(module, module_path, qt6_module)
        self.binding_info = ", ".join(filter(None, [module_path, qt6_module_path]))

    def enums_for_qt_py(self):
        """Include enums for common members of Qt.py.

        Requires QT5_BINDING and QT6_BINDING to be installed.
        """
        self.qt5 = qt_for_binding(self.QT5_BINDING)
        self.qt6 = importlib.import_module(self.QT6_BINDING)

        for module_name in self.qt5._common_members:
            if not hasattr(self.qt5, module_name):
                self.modules_not_loaded.add(module_name)
                print(f"Module not loaded: {module_name}", file=sys.stderr)
                continue
            try:
                importlib.import_module(f"{self.QT6_BINDING}.{module_name}")
            except ImportError:
                print(
                    f"{self.QT6_BINDING} module not loaded: {module_name}",
                    file=sys.stderr,
                )
            module = getattr(self.qt5, module_name)
            self.enums_for_module(module)

        self.binding_info = (
            f"{self.qt5.__binding__}=={self.qt5.__binding_version__}, "
            f"{self.QT6_BINDING}=={self.qt6.__version__}"
        )

    def load_enums(self, data=None):
        """Include enums from data, defaults to the baked ENUM_DATA."""
        if data is None:
            data = decode_enum_data(ENUM_DATA)
        self.binding_info = data.get("BINDING_INFO", self.binding_info)
        for module_name, classes in data.items():
            # Skip BINDING_INFO, etc.
            if not isinstance(classes, dict):
                continue
            for cls_name, enums in classes.items():
                for enum_name, names in enums.items():
                    for name in names:
                        # Renamed values are stored as `name=qt6_name`:
                        # "MidButton=MiddleButton" -> ("MidButton", "MiddleButton")
                        # "WA_MacNoShadow=" -> ("WA_MacNoShadow", ""), no Qt6 equivalent
                        # "A4=QPageSize.PageSizeId.A4" is also not equivalent, Qt6 moved it
                        # "Box" -> ("Box", None) and qt6_name defaults to name
                        name, sep, value = name.partition("=")
                        qt6_name = value if sep else None
                        self.add_enum(module_name, cls_name, enum_name, name, qt6_name)

    def load_enum_files(self, paths):
        """Include enums from json files in the `--generate` format."""
        for path in paths or []:
            with path.open(encoding="utf-8") as f:
                self.load_enums(json.load(f))

    def enum_data(self) -> dict:
        """Returns the enums as {module: {class: {enum: [names]}}} for load_enums.

        Names Qt6 renamed are stored as "name=qt6_name" and names without a Qt6
        equivalent as "name=" or "name=Class.Enum.name" if Qt6 moved it.
        BINDING_INFO is the bindings used, MODULES_NOT_LOADED is only added if modules failed to load:
            {
                "BINDING_INFO": "PySide2==5.15.2.1, PySide6==6.5.3",
                "MODULES_NOT_LOADED": ["QtWebEngineWidgets"],
                "QtCore": {
                    "Qt": {
                        "MouseButton": ["LeftButton", "MidButton=MiddleButton"],
                    },
                },
            }
        """
        data: dict = {}
        for module_name, enums in self.enum_module.items():
            for short_name, full_names in enums.items():
                # "Qt.MidButton" -> "MidButton"
                name = short_name.split(".")[1]
                for full_name in full_names:
                    # "Qt.MouseButton.MiddleButton" -> stored as "MidButton=MiddleButton"
                    cls_name, enum_name, qt6_name = full_name.split(".")
                    if short_name in self.no_qt6:
                        entry = f"{name}={self.no_qt6[short_name]}"
                    else:
                        entry = name if qt6_name == name else f"{name}={qt6_name}"
                    names = data.setdefault(module_name, {}).setdefault(cls_name, {})
                    names = names.setdefault(enum_name, [])
                    if entry not in names:
                        names.append(entry)
        data["BINDING_INFO"] = self.binding_info
        if self.modules_not_loaded:
            data["MODULES_NOT_LOADED"] = sorted(self.modules_not_loaded)
        return data

    def split_content(self, content: str, relative_path: Path) -> list:
        """Split content into a list of `(text, is_code)`, see split_code.

        Everything is code unless code_only is enabled. If the file can't be
        tokenized none of it is.
        """
        if not self.code_only:
            return [(content, True)]
        try:
            return split_code(content)
        except (tokenize.TokenError, SyntaxError) as error:
            self.failed.add(relative_path)
            print(f"Failed to parse {relative_path}: {error}", file=sys.stderr)
            return [(content, False)]

    def read_file(self, filepath: Path, root: Path) -> tuple:
        """Returns the content of a python file and its encoding.

        Uses the encoding python does, utf-8 unless the file has a coding comment.
        Both are None if the file can't be decoded, using replacement characters
        would lose data when saving it. Newlines are not changed.
        """
        data = filepath.read_bytes()
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
            return data.decode(encoding), encoding
        except (SyntaxError, UnicodeDecodeError) as error:
            relative_path = filepath.relative_to(root)
            self.failed.add(relative_path)
            print(f"Failed to read {relative_path}: {error}", file=sys.stderr)
            return None, None

    def convert_enums_in_file(self, filepath: Path, root: Path, dry_run: bool) -> int:
        """Convert the enums in the given file.

        Returns the number of enums converted. Uses of enums without a Qt6
        equivalent are reported and added to `self.manual_fixes` instead.

        Based on https://stackoverflow.com/a/72658216 by Kristof Mulier
        """
        # Read the content
        content, encoding = self.read_file(filepath, root)
        if content is None:
            return 0

        relative_path = filepath.relative_to(root)
        sections = self.split_content(content, relative_path)
        changes = 0
        # Every `Class.name` in the file. Searching the file for each of the keys in
        # 'self.enum_map' is much slower.
        names = {
            f"{cls_name}.{name}"
            for cls_name, name in re.findall(r"\b(\w+)(?=\.(\w+))", content)
        }
        # Loop over all the keys in 'self.enum_map'. Perform a replacement in the
        # 'content' for each of them.
        for k, v in self.enum_map.items():
            if k not in names:
                continue
            # Compile a regex pattern that only looks for the old enum (represented
            # by the key of 'self.enum_map') if it is surrounded by bounds. What we
            # want to avoid is a situation like this:
            #     k = 'Qt.Window'
            #     k found in 'qt.Qt.WindowType.Window'
            # In the situation above, k is found in 'qt.Qt.WindowType.Window' such
            # that a replacement will take place there, messing up the code! By
            # surrounding k with bounds in the regex pattern, this won't happen.
            p = re.compile(rf"\b{re.escape(k)}\b")

            if k in self.no_qt6 or self.is_pyqt6_missing(v):
                # Conversions don't add or remove lines so these line numbers
                # match the original file
                lineno = 1
                for text, is_code in sections:
                    for match in p.finditer(text) if is_code else ():
                        match_lineno = lineno + text.count("\n", 0, match.start())
                        if k in self.no_qt6:
                            self.report_no_qt6(relative_path, match_lineno, k, k)
                        else:
                            self.warn_pyqt6(relative_path, match_lineno, v)
                    lineno += text.count("\n")
            if k in self.no_qt6:
                continue

            # Substitute all occurrences of k (key) in the code with v (value). The
            # 'subn()' method returns a tuple (new_string, number_of_subs_made).
            n = 0
            for i, (text, is_code) in enumerate(sections):
                if is_code:
                    text, count = p.subn(v, text)
                    sections[i] = (text, is_code)
                    n += count
            if n == 0:
                continue
            q = "'"
            print(f"{q}{relative_path}{q}: Replace {q}{k}{q} => {q}{v}{q} ({n})")
            content = "".join(text for text, _ in sections)
            # Record the number of enums updated in this file
            changes += n

        if self.infer:
            content, n = self.infer_enums_in_content(content, filepath, root)
            changes += n

        if dry_run or not changes:
            return changes

        try:
            filepath.write_bytes(content.encode(encoding))
        except OSError as error:
            # For example read-only files, the other files can still be converted
            self.failed.add(relative_path)
            print(f"Failed to save {relative_path}: {error}", file=sys.stderr)
            return 0
        return changes

    def report_no_qt6(
        self, relative_path: Path, lineno: int, search: str, short_name: str
    ):
        """Report code using an enum that doesn't have a Qt6 equivalent.

        search is the code using it, like `self.A4` for `QPrinter.A4`.
        """
        self.manual_fixes += 1
        q = "'"
        name = f"{q}{search}{q}"
        if short_name != search:
            name = f"{name} ({short_name})"
        msg = f"{name} has no Qt6 equivalent, fix manually"
        suggestion = self.suggestion(short_name)
        if suggestion:
            msg = f"{msg}: use {suggestion}"
        print(f"{q}{relative_path}{q}:{lineno}: {msg}")

    def report_import(
        self, relative_path: Path, lineno: int, search: str, full_name: str
    ):
        """Report an enum not converted because it's unknown what to import."""
        self.import_fixes += 1
        q = "'"
        msg = f"{q}{search}{q} => {q}{full_name}{q} needs an import, fix manually"
        print(f"{q}{relative_path}{q}:{lineno}: {msg}")

    @staticmethod
    def is_pyqt6_missing(full_name: str) -> bool:
        """Returns if a name like "Qt.PenStyle.MPenStyle" is in PYQT6_MISSING."""
        return full_name.partition(".")[2] in PYQT6_MISSING

    def warn_pyqt6(self, relative_path: Path, lineno: int, full_name: str):
        """Warn that code is converted to an enum PyQt6 doesn't have."""
        self.pyqt6_warnings += 1
        q = "'"
        msg = f"Warning: {q}{full_name}{q} doesn't exist in PyQt6"
        suggestion = PYQT6_MISSING[full_name.partition(".")[2]]
        if suggestion:
            msg = f"{msg}: {suggestion}"
        print(f"{q}{relative_path}{q}:{lineno}: {msg}")

    def qt_enum_for_class(self, cls_def, attrname: str) -> Optional[str]:
        """Returns the short enum name for attrname on an astroid ClassDef.

        Walks the inheritance tree breadth first so the closest Qt class is
        used. Returns None if a non-Qt class in the tree defines attrname.
        """
        queue = [cls_def]
        visited = set()
        while queue:
            current = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)

            short_name = f"{current.name}.{attrname}"
            if short_name in self.enum_map:
                return short_name
            if attrname in current.locals or attrname in current.instance_attrs:
                # The user's code defines this attribute, it's not a Qt enum
                return None

            for base in current.bases:
                # Qt.py's modules generally can't be inferred so check the
                # name the code uses for the base class.
                if isinstance(base, nodes.Name):
                    base_name = base.name
                elif isinstance(base, nodes.Attribute):
                    base_name = base.attrname
                else:
                    base_name = None
                if base_name and f"{base_name}.{attrname}" in self.enum_map:
                    return f"{base_name}.{attrname}"

                # Infer the base class so we can keep walking up the tree
                try:
                    for inferred in base.infer():
                        if isinstance(inferred, nodes.ClassDef):
                            queue.append(inferred)
                except astroid.InferenceError:
                    continue
        return None

    def infer_enums_in_content(self, content: str, filepath: Path, root: Path):
        """Use astroid inference to convert enums accessed from Qt instances
        or subclasses of Qt classes. Adds any imports required by the change.

        Returns the updated content and the number of enums converted.
        """
        relative_path = filepath.relative_to(root)
        try:
            module = astroid.parse(content, path=str(filepath))
        except Exception as error:
            self.failed.add(relative_path)
            print(f"Failed to parse {relative_path}: {error}", file=sys.stderr)
            return content, 0

        # Split into lines keeping their "\n", like apply_replacements
        lines = re.findall(r"[^\n]*\n|[^\n]+$", content)

        def source(node):
            """Returns the code of node, or None if its location is wrong.

            Before python 3.12 the location of nodes in multi-line f-strings
            can be wrong, using it would modify unrelated code.
            """
            if node.lineno > len(lines):
                return None
            # astroid column offsets are utf-8 byte offsets, not str indexes
            line = lines[node.lineno - 1].encode("utf-8")
            code = line[node.col_offset : node.end_col_offset]
            try:
                found = astroid.extract_node(code.decode("utf-8"))
            except (ValueError, astroid.AstroidSyntaxError):
                return None
            # Compare the parsed code so differences in formatting are ignored
            if found.as_string() != node.as_string():
                return None
            return code.decode("utf-8")

        # Prefer `from Qt.QtWidgets import QFrame` style imports unless only
        # `from Qt import QtWidgets` style imports are used.
        qt_package = self._qt_package(module)
        qt_imports = [
            node
            for node in module.body
            if isinstance(node, nodes.ImportFrom)
            and f"{self._import_path(node)}.".startswith(f"{qt_package}.")
        ]
        from_qt = bool(qt_imports) and all(
            self._import_path(n) == qt_package for n in qt_imports
        )

        replacements = []
        # The location of each replacement
        replaced = set()
        needed_imports: dict[str, set[str]] = {}
        q = "'"
        for node in module.nodes_of_class(nodes.Attribute):
            if node.attrname not in self.enum_names:
                continue
            # Replacement only supports nodes on a single line
            if node.lineno != node.end_lineno:
                continue
            # Replacing `self.widget().Box` would remove the function call
            if any(True for _ in node.expr.nodes_of_class(nodes.Call)):
                continue

            candidates = set()
            try:
                inferred_values = list(node.expr.infer())
            except astroid.InferenceError:
                continue
            for inferred in inferred_values:
                if isinstance(inferred, nodes.ClassDef):
                    cls_def = inferred
                elif isinstance(inferred, bases.Instance):
                    cls_def = inferred._proxied
                else:
                    continue
                short_name = self.qt_enum_for_class(cls_def, node.attrname)
                if short_name:
                    candidates.add(short_name)

            # Ambiguous uses are left for the --partial check to report
            if len(candidates) != 1:
                continue

            short_name = candidates.pop()
            search = source(node)
            if short_name in self.no_qt6:
                search = search or node.as_string()
                # "QtCore.Qt.WA_MacNoShadow" -> "Qt.WA_MacNoShadow", those were
                # already reported by convert_enums_in_file
                if ".".join(search.split(".")[-2:]) not in self.no_qt6:
                    self.report_no_qt6(relative_path, node.lineno, search, short_name)
                continue
            # If the location is wrong it could also be the location of another
            # node with the same code. These are left for the --partial check.
            location = (node.lineno, node.col_offset)
            if search is None or location in replaced:
                continue
            replaced.add(location)
            full_name = self.enum_map[short_name]
            module_name = self.enum_module_names[short_name]
            # "QFrame.Shape.Box" -> "QFrame"
            cls_name = full_name.split(".")[0]

            # Use the names already accessible to this code if possible,
            # otherwise import the names required by the replacement.
            imported = set()
            if "." in module_name:
                imported = self._imported_module_names(node, module_name)
            if self._is_name_defined(node, cls_name):
                rep = full_name
            elif len(imported) > 1:
                # Different names depending on the binding
                self.report_import(relative_path, node.lineno, search, full_name)
                continue
            elif imported:
                # "PyQt5.Qsci" -> "Qsci.QsciScintilla.EolMode.EolUnix"
                rep = f"{imported.pop()}.{full_name}"
            elif "." in module_name:
                # `--enums` modules not in Qt.py use their import path like "PyQt5.Qsci"
                needed_imports.setdefault(module_name, set()).add(cls_name)
                rep = full_name
            elif self._is_name_defined(node, module_name):
                rep = f"{module_name}.{full_name}"
            elif qt_package is None:
                self.report_import(relative_path, node.lineno, search, full_name)
                continue
            elif from_qt:
                needed_imports.setdefault(qt_package, set()).add(module_name)
                rep = f"{module_name}.{full_name}"
            else:
                modname = f"{qt_package}.{module_name}"
                needed_imports.setdefault(modname, set()).add(cls_name)
                rep = full_name

            if search == rep:
                continue
            print(
                f"{q}{relative_path}{q}:{node.lineno}: Replace "
                f"{q}{search}{q} => {q}{rep}{q}"
            )
            if self.is_pyqt6_missing(full_name):
                self.warn_pyqt6(relative_path, node.lineno, full_name)
            replacements.append(
                Replacement(
                    node.lineno, node.col_offset, node.end_col_offset, search, rep
                )
            )

        # Add new imports after the last Qt import, falling back to the last
        # import, then the docstring, then any comments at the top of the file.
        # Imports after the first replacement are ignored, it may need the new one.
        first = min((r.lineno for r in replacements), default=0)
        imports = [
            n
            for n in module.body
            if isinstance(n, (nodes.Import, nodes.ImportFrom)) and n.end_lineno < first
        ]
        qt_imports = [n for n in qt_imports if n in imports]
        anchor = (qt_imports or imports or [module.doc_node])[-1]
        if anchor:
            lineno = anchor.end_lineno + 1
        else:
            # Python only finds "#!" and coding comments on the first lines
            header = re.match(r"(?:[^\S\n]*(?:#[^\n]*)?\n)*", content)
            lineno = header.group().count("\n") + 1
        nl = "\r\n" if "\r\n" in content else "\n"
        for modname, names in sorted(needed_imports.items()):
            text = f"from {modname} import {', '.join(sorted(names))}"
            replacements.append(Replacement(lineno, 0, 0, "", f"{text}{nl}"))
            print(f"{q}{relative_path}{q}: Add import {q}{text}{q}")

        if not replacements:
            return content, 0
        # Count enum replacements, import insertions have an empty search
        changes = len([r for r in replacements if r.search])
        return apply_replacements(content, replacements), changes

    @staticmethod
    def _import_path(node) -> str:
        """Returns the module of an ImportFrom node including any leading dots."""
        return "." * (node.level or 0) + node.modname

    @classmethod
    def _qt_package(cls, module) -> Optional[str]:
        """Returns the path module imports Qt.py from, like "studio.vendor.Qt".

        Defaults to "Qt". Returns None if it's imported from more than one path or
        the code only uses something else, like importing PySide6 directly.
        """
        packages = set()
        other = False
        for node in module.nodes_of_class((nodes.Import, nodes.ImportFrom)):
            if isinstance(node, nodes.ImportFrom):
                paths = [cls._import_path(node)]
            else:
                paths = [name for name, _ in node.names]
            for path in paths:
                # "studio.vendor.Qt.QtCore" -> "studio.vendor.Qt"
                match = re.fullmatch(r"(\.*(?:\w+\.)*Qt)(?:\.\w+)?", path)
                if re.match(r"(PySide|PyQt)\d", path):
                    other = True
                elif match:
                    packages.add(match.group(1))
                elif isinstance(node, nodes.ImportFrom):
                    # `from studio.vendor import Qt` could be Qt.py or QtCore.Qt
                    other = other or any(name == "Qt" for name, _ in node.names)
        if packages:
            return packages.pop() if len(packages) == 1 else None
        return None if other else "Qt"

    @staticmethod
    def _is_name_defined(node, name: str) -> bool:
        """Returns if name is accessible from node. Ignores `import name` so
        `import Qt` is not mistaken for the `QtCore.Qt` class."""
        assignments = QtEnumConverter._runtime_assignments(node, name)
        return bool(assignments) and not any(
            isinstance(a, nodes.Import) for a in assignments
        )

    @staticmethod
    def _runtime_assignments(node, name: str) -> list:
        """Returns the nodes that define name for node when the code is run.

        This ignores `if TYPE_CHECKING:` blocks as they are never run.
        """

        def is_type_checking(child):
            while child.parent:
                parent = child.parent
                # The else block is run
                if isinstance(parent, nodes.If) and child in parent.body:
                    # `TYPE_CHECKING` or `typing.TYPE_CHECKING`
                    test = parent.test.as_string()
                    if test.rpartition(".")[2] == "TYPE_CHECKING":
                        return True
                child = parent
            return False

        _, assignments = node.scope().scope_lookup(node, name)
        return [a for a in assignments if not is_type_checking(a)]

    @classmethod
    def _imported_module_names(cls, node, module_path: str) -> set:
        """Returns the names node can use to access a module that is imported.

        The package is ignored, so for "PyQt5.Qsci" this is "Qsci" for both
        `from PyQt5 import Qsci` and `from PyQt6 import Qsci`, and "PyQt6.Qsci" for
        `import PyQt6.Qsci`. Has more than one name if the imports are different.
        """
        module_name = module_path.rpartition(".")[2]
        ret = set()
        for imp in node.root().nodes_of_class((nodes.Import, nodes.ImportFrom)):
            for name, alias in imp.names:
                if isinstance(imp, nodes.ImportFrom):
                    # `from studio.Editor import Editor` is a class not the module
                    if name != module_name or imp.modname.split(".")[-1] == name:
                        continue
                elif "." not in name or name.rpartition(".")[2] != module_name:
                    continue
                access = alias or name
                # `import PyQt6.Qsci` defines "PyQt6"
                assignments = cls._runtime_assignments(node, access.split(".")[0])
                if isinstance(imp, nodes.Import) and not alias:
                    # Other `import PyQt6.QtCore` also define "PyQt6"
                    found = any(isinstance(a, nodes.Import) for a in assignments)
                else:
                    found = imp in assignments
                if found:
                    ret.add(access)
        return ret

    def find_partials(self, filepath: Path, root: Path) -> int:
        """Find and report potential partial Enum uses

        We can't automatically replace them as this has a high likelihood of
        false positives.
        """
        if not self.partial_enum:
            # Matches any enum value name after a "." like `self.Box`, but not
            # names that only start with one like `self.BoxLayout`. `QtCore.Signal`
            # and `QtCore.Slot` are not enums, but share their name with one.
            self.partial_enum = re.compile(
                rf"(?<!\bQtCore)\.({'|'.join(self.enum_names)})(?!\w)"
            )

        # Read the content
        content, _ = self.read_file(filepath, root)
        if content is None:
            return 0

        changes = 0
        relative = filepath.relative_to(root)
        # Remove skipped text but keep its newlines so line numbers match content
        code = "".join(
            text if is_code else "\n" * text.count("\n")
            for text, is_code in self.split_content(content, relative)
        )
        for ln, (line, code_line) in enumerate(
            zip(content.split("\n"), code.split("\n"))
        ):
            # Removing the full names below is slow, skip lines that can't match
            if not self.partial_enum.search(code_line):
                continue
            clean_line = code_line.rstrip()
            matches = set()
            for v in self.enum_map.values():
                clean_line = clean_line.replace(v, "")

            for match in self.partial_enum.findall(clean_line):
                matches.add(match)
            if matches:
                if self.verbosity >= 0:
                    print(
                        f'File: "{relative}", line:{ln + 1}, for {", ".join(matches)}'
                    )
                if self.verbosity >= 1:
                    print(f"    {line.strip()}")
                changes += 1

        return changes

    def convert_all(self, directory: Path, dry_run: bool, partial: bool = False) -> int:
        """Search and replace all enums. directory can also be a single file."""
        if not self.enum_map:
            # Used from python without calling load_enums first
            self.load_enums()

        if directory.is_file():
            if partial:
                return self.find_partials(directory, directory.parent)
            return self.convert_enums_in_file(directory, directory.parent, dry_run)

        ignored = [directory / i for i in self.ignored]
        changes = 0
        # Using os.walk instead of pathlib's walk to support older python's
        for _root, _, files in os.walk(directory):
            root = Path(_root)
            if "pyvenv.cfg" in files:
                # A virtual environment, don't modify installed packages
                ignored.append(root)
            if any(root.is_relative_to(ignore) for ignore in ignored):
                if self.verbosity >= 1:
                    print(f"Ignoring: {root}", file=sys.stderr)
                continue
            for f in files:
                filepath = root / f
                if filepath.suffix != ".py":
                    continue
                if self.verbosity >= 2:
                    print(f"Checking: {filepath}")
                if partial:
                    changes += self.find_partials(filepath, directory)
                else:
                    changes += self.convert_enums_in_file(filepath, directory, dry_run)

        return changes


class DuplicateEnums:
    """Find all Qt6 enums that have duplicate short names using PySide6."""

    def __init__(self, binding="PySide6"):
        self.Qt = qt_for_binding(binding)

    def enums_for_module(self, module):
        """Include enums for all classes in this module."""
        cls_map = {}
        for cls_name in dir(module):
            cls = getattr(module, cls_name)
            enum_map = {}
            for name in dir(cls):
                try:
                    obj = getattr(cls, name)
                except AttributeError:
                    pass
                if isinstance(obj, enum.EnumMeta):
                    for e in obj:
                        # Store the name and value of each enum
                        enum_name = f"{name}.{e.name}"
                        value = f"{enum_name}, {e.value}"
                        enum_map.setdefault(e.name, []).append(value)

            # Add to cls_map only if a duplicate short enum name is found.
            dupe_map = {k: e for k, e in enum_map.items() if len(e) > 1}
            if dupe_map:
                cls_map.setdefault(cls_name, {}).update(dupe_map)

        return cls_map

    def enums_for_qt_py(self):
        """Include enums for common members of Qt.py."""
        ret = {}
        for module_name in self.Qt._common_members:
            if not hasattr(self.Qt, module_name):
                print(f"Module not loaded: {module_name}", file=sys.stderr)
                continue
            module = getattr(self.Qt, f"_{module_name}")
            enums = self.enums_for_module(module)
            if enums:
                ret[module_name] = enums
        return ret


def parse_args():
    parser = argparse.ArgumentParser(
        description="Convert Qt5 enums to fully qualified enums for Qt6 compliance. "
        "Without other options this only reports the enums that require changes."
    )
    parser.add_argument(
        "target",
        type=Path,
        nargs="?",
        help="Python file or directory to process recursively. Required unless "
        "using --show, --generate or --bake.",
    )
    parser.add_argument(
        "-v",
        "--verbosity",
        action="count",
        default=0,
        help="Increase the verbosity of the output.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="count",
        default=0,
        help="Decrease the verbosity of the output.",
    )

    actions = parser.add_argument_group(
        "actions", "What to do with the enums found in target."
    )
    actions.add_argument(
        "-w",
        "--write",
        action="store_true",
        help="Write changes to the files. This does not create backups.",
    )
    actions.add_argument(
        "--check",
        action="store_true",
        help="Return 1 if any enums were/require changing, including those that "
        "need to be fixed manually, or if any files could not be checked. Can be "
        "used with --write. Use this to check for enum use regression.",
    )
    actions.add_argument(
        "--partial",
        action="store_true",
        help="Only report potential enum uses that can not be automatically fixed, "
        "nothing is converted. This can happen if the code accesses enums from the "
        "instance instead of directly from the class name. Can't be used with "
        "--write, see --infer.",
    )

    search = parser.add_argument_group(
        "search options", "Control which enums are found in target."
    )
    search.add_argument(
        "--ignored",
        default=QtEnumConverter.DEFAULT_IGNORED,
        help="A comma separated list of relative file paths to ignore. Virtual "
        "environments containing a pyvenv.cfg file are always ignored. "
        f"Defaults to: {QtEnumConverter.DEFAULT_IGNORED}",
    )
    search.add_argument(
        "--code-only",
        action="store_true",
        help="Skip enums in comments and strings. f-strings are not skipped as "
        "they can contain code. Files that aren't valid python are skipped.",
    )
    search.add_argument(
        "--infer",
        action="store_true",
        help="Also use astroid's type inference to convert enums accessed from "
        "instances or subclasses of Qt classes like `self.Box`, adding any "
        "imports required. Requires astroid to be installed.",
    )
    search.add_argument(
        "--enums",
        type=Path,
        action="append",
        metavar="PATH",
        help="Also convert the enums in this json file saved by --generate. Use "
        "this for modules not in Qt.py. Can be used more than once.",
    )

    mapping = parser.add_argument_group(
        "enum mapping",
        "Show or update the enums that can be converted. These don't use target.",
    )
    mapping.add_argument(
        "--show",
        choices=["map", "modules", "dups"],
        help="Print enum mappings as json. map: shows the mapping of short to "
        "fully qualified enums used to convert. modules: shows that mapping "
        "including the module it belongs to. dups: shows enums in PySide6 that "
        "have duplicate names on the same class causing ambiguity with short "
        "names. dups requires PySide6 installed.",
    )
    mapping.add_argument(
        "--generate",
        type=Path,
        metavar="PATH",
        help="Generate the enum mapping and save it as json to PATH. Requires "
        f"{QtEnumConverter.QT5_BINDING} and {QtEnumConverter.QT6_BINDING} installed, "
        "unless using --generate-module.",
    )
    mapping.add_argument(
        "--generate-module",
        metavar="IMPORT_PATH",
        help="Use with --generate to save the enums of this module instead of "
        "Qt.py's, like PyQt5.Qsci. Use the saved json with --enums.",
    )
    mapping.add_argument(
        "--generate-qt6-module",
        metavar="IMPORT_PATH",
        help="The Qt6 version of --generate-module like PyQt6.Qsci. Optional, used to "
        "convert aliases Qt6 removed to their Qt6 name.",
    )
    mapping.add_argument(
        "--bake",
        type=Path,
        metavar="PATH",
        help="Replace ENUM_DATA in this script with the json saved by --generate.",
    )

    args = parser.parse_args()
    if not (args.show or args.generate or args.bake):
        # Without this a wrong path passes `--check`
        if args.target is None:
            parser.error("target is required")
        if not args.target.exists():
            parser.error(f"target doesn't exist: {args.target}")
    if args.partial and args.write:
        parser.error("--partial only reports enums, it can't be used with --write")
    return args


def encode_enum_data(data: dict) -> str:
    """Compress the json data from `--generate` into the ENUM_DATA format."""
    text = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return base64.b85encode(zlib.compress(text.encode("utf-8"), 9)).decode("ascii")


def decode_enum_data(encoded: str) -> dict:
    """Returns the json data compressed by encode_enum_data."""
    return json.loads(zlib.decompress(base64.b85decode(encoded)))


def bake(path: Path):
    """Replace ENUM_DATA in this file with the json data saved in path."""
    with path.open(encoding="utf-8") as f:
        encoded = encode_enum_data(json.load(f))
    # Preserve this file's line endings
    with open(__file__, encoding="utf-8", newline="") as f:
        code = f.read()
    nl = "\r\n" if "\r\n" in code else "\n"
    # Split the data into 80 character string literals python joins together
    lines = "".join(
        f'    "{encoded[i : i + 80]}"{nl}' for i in range(0, len(encoded), 80)
    )
    # Replace everything from the `ENUM_DATA = (` line to the first line
    # starting with `)`, which closes the ENUM_DATA string literals
    code, count = re.subn(
        r"^ENUM_DATA = \(\r?\n.*?^\)\r?\n",
        lambda _: f"ENUM_DATA = ({nl}{lines}){nl}",
        code,
        count=1,
        flags=re.MULTILINE | re.DOTALL,
    )
    if count != 1:
        raise RuntimeError(f"ENUM_DATA not found in {__file__}")
    with open(__file__, "w", encoding="utf-8", newline="") as f:
        f.write(code)
    print(f"Baked {path} into {__file__}")


# The enum mapping generated by `--generate` as zlib compressed and base85
# encoded json. Update it using `--bake`, see the module docstring.
ENUM_DATA = (
    "c-ri}YjYbpk|_FDZuqlf!j>QH-Uxl*L$9_-szu3a_lCj&vLF)8Vu4c+N%X||?>Ap~RFSmy?A`HB%tc3A"
    "L?%!u00ks66N$`!yy{<!hZp0sZx`d!$*cc(b+w(EOdlN|fB4(m4}UxQ+uPUw52HRFAAkJYhrhjh_4?KC"
    "^}v?;)qnis)$hGoRhMdB_X@LCwXp?ahdS4ozOuQQZ(se#e=<hjEp;)i?PjAhsO7WPn;3Kd`qj{sdd{`{"
    "=c~S&ubxziMNe%>DJU|nRjo1mN;MVLbKMk$DHg9VPip!<uS3f&YP}xWOy}6LOSQF4Jy@z@q0dcGV@2n-"
    "G~aDet9)w9ny{~5jqOg+*RQ_lvNrRmT<b-brmBC+i>^xhy!|O}x>2)S|C~3Ks;G>cKmoehZs=>DJlDD`"
    "R34Rk{pzCFL2{*TGM<&T+5F4Q$bR$ipi6AdWTOil*3(=q@W~z&D)7mZXP89r=%mQEIFS0urEHB4VdYw7"
    "g2d!qY2fXzU)|_u9Oav`DdvhWx5bQJNKK+*^cXi~TkBp~sx7vruPXiV{bb|1*_**9niPy4>bcFJMJHux"
    "%L-~@^hv>JkGL)K2zRk4fI=Lo0f!krnaL6P_eSN2oUBdVK~hTx&=`6WTRMO-qZVe5s+j95Rn;dnZbMb8"
    "8w=B}TwvD$Ie9oWIi}B4Ia3SWlad#Ct`{mFH|rUE3lC4tdXsCKZ64>KV$;-<riQ=V5JWwy++?@)!>4Io"
    "a+k-Nz8th-2>qi^=8E4I`gsG>NN4?0s}*5Zg?%bQ0RrWPw?)-#Ht-E}Mi@U1@Gh;^_|<tD@w=~e)#SAs"
    "8tS@llzYKsg)`MHCjRp9<@_w*w0~@9n;8w>X>L{Re&2qC)VazZ99D(_QX@q@hEc1{qsDc)pwVp&tFQh>"
    "Eo8=e6!h6F3Z1z}xz9_JXD5#uNzFe(>*sU5sfVTAR7_yt@gA+wUY5~hXNWTce682^(Zi3hNCrT-N}C6a"
    "e+p5X4bTe0x$^t5SsOjnYH#s??>uk{t=RWgrlFny?JIJnfQUgq_GA%N+Lv)>ip)M;%%d7<oZa9NfON82"
    "1~`n}AUB(tWg<ApZKd7s)IQWe5;ZNCD^+M5R~%vZeAPAdA-oQe&-F+b4MH%dX{-iKS=rK;3gZ<%(@+CF"
    "1A@lHn-H*lSe(DZQY}t!KaljLR*zcJBkPl}ST?q(7_>NPhucD}%^Wt>4eU@`|Navo5E;^~@cNSi_roj{"
    "k@wN>-BQ)n&C*mz*ol;Hcyy2s3GF_$^QHpw+SE7J*Fwk(pAD3TlF_6%ZR)1f1C{5Tc?P`(L`Y2@VOR{k"
    "_N-L1&wA@V5rQMzRFbt>nt3&y>q56bLMtmC%AE{1t~(hr$Q?WlaSL~@^IaS~Tkd@&<?MYY<?MSYb(bj^"
    "OxF2oZ~nmtuS#82dvmT~(y40CQ@b_6EHmGCu)tc-qQDWj)_-r{+abi?4S#Oz6)Yg)mRcjy8icstxQcP?"
    "C5aT(Pa0Z>BV8|T)`os>bh)K%c<VX~$<RADdtx3A(3kMrz(yJ&_R}ZEhYq@i({Fc`Tv}iWL!BcvKf4@2"
    "OG@b06Rx&nhh@4Imz=^FNAUA)MWY41RJc|!35>^siB>Fq$bM7TFmAKlO^*ocMkGRok%?yxrGa6YuaHE9"
    "`YCfv+hACxV_iSla&@gY`Sx~`$sRC<LCXz%?;eoA{Vh9G#5MC!erWS<3D-tj=x@Xtgikdov1EH6yi&}+"
    "clR2es$F8n*Z}6Lez4`*?FSB?HsynwQweKimh+zD6QNZ!Vg1A*gsCG=*uPC4*}D_@B{`j!T1)qw0KsUR"
    "hXf4pM$xyME`bx96Ww*mh};6|Nq(Z$iy+U}(2J>^uYhHcl-oL|8?EQdS0Y8gq+XgrPk|NUMn%XwASEoO"
    "AhxM)%!bn2T)ST{_wXEZXg@wA&ecR!P=++Xa&JAFmgg>7W(xyu+A$O+8N)lP;by7V(c70W1H)3hF>Ctl"
    "z%b{17506Exo?t+a+>+FuNS6pzyPIy+(FFXQ_>H>ZLw%?h>UPsBA2^VJOddDpG*i!JoS8<Rw#>BLe}Af"
    "6R*l28K8^MS)L3LAIXS*Ze1l2b&F;tqgyQH9{!C{ZH|v|H>S?JIFJkdYyX^-AWQfHf9lfGcVVWRnQ*&a"
    "t0KFEDd<GRf4p*nE9_dCE>26kmTjGu2$$oj*{uWCNaciJELHU$a5`F+-&Ni#7tI=3#*qj#^gyqY(oA9y"
    "vF8zz#$f{HdZ?=9oh>tds#6uTW}{FViy9kMd}%@c7NoSEMCt<m(L}HQ`3jgpx!u%u!Q8_+bOvA4%NI~>"
    "y<FoPKI{2ht-c){y{9dkfe#-8@a|KT^Wp6g?oQcz`ul;2XFgr3cTz(DsSXcvEgs~0Ao-Sm_+d=YV_4>s"
    "U|h{ntx=8b+Au-=Mme6PTvAMcOiB}!lrILD(#$Aa{FkPNc`e|*h^O%3X)^&LH8+*$GMEnxC^ta@=H3xh"
    "EIwJuzA~_7*?^P@?Ga2+HjpmmQ~_I0`XBg$?rp!<-`;+ELmJX=M<MZ+6Ym`6UBIw9_1k-w_1<N@|90dO"
    "zRY`<_}~&BUE&v)_~a75a^i!l`Gcz&5&;!(M?Uq=r{4S22bc22d?{bZm-*-tzqrIFmylM0Ag4%avEJY?"
    "x*>FPfON|vSU=0LT5BixW5y{k52`-qU9iYh4qS}G@ze0Ba-cK3y&$QwrH1_)7I6hn(CQSFJYcw($!nfy"
    "s9&h6k*aVm^zs}ERGfmH6Br}}2C(l<H7OlgwB$0w62OXtKMj0>5+w?Bv0@fKBQemir9=~kwsyb0B7?sX"
    "!X>3~n4E6cKt@+YuXMRK6%L#<7N@DabGof+y?(_yAIZjfOW8Q(f!sJEj*UNsf3<YvQc;q1cmv+ynNROM"
    "F;9eFg<AvF(2HR>S@$^=E(<dHTX`{l3uy|gdPukBhyMclrfSykxwLEBDez*jwQbkAbb4&#B8Ztbvy6lg"
    "OCN`8-6zy1O;XY%B~4P&BqdE!(j+BKQqm+PO;XY%B~8-L(<Gg!3cqPnKI)hY@9XbIm(vYOZN$?-Db1yj"
    "m8)vIrfmnUFF0YFV$K`Wz?5@NG&AE;{NzP(l7k>4SmdE70ep|I2-Bf1fP8hB_B8?!SA}3y+wYCaqI6jY"
    "fXN*JQ|{bF;fsf|p`esPJ((hLk2-?`MJ5uy>2bqDv!g~+lE<Od`p|Yr`61<WRG}YOPKQe4L1i$iO}ggN"
    ")H?yVg9Jz)!^lPB7L8gMvuQLPZU%jsC_JNbwE?ly%lZSHj&5Edwd>6)n>V!<33Ox&3wxTGQ$ZG?aTCGC"
    "KY;%8;$_*{39Ya=T^7GHNs&p4Oj2Z$B9j!Eq{t*iCMhyWkx7b7QsmE*A~AVsE!p+M{J_IH!d2dyKF=9J"
    "=UFPZ3p|cP7RWv7;OBYXWE$tcuE(}U+FVv41IL>dt*`D*nflbic2{bT`{V6fDNjwUqGtY&-fAFwc0Q@p"
    "Vi7O4`p(LGU^iQrK2^2K9S}^>k@0isaDG^Mlo(Yw7)e@4BhMWmU{fOqsaXWsrkr~i$7K?%=WmN@qvx~{"
    "IusqLGjPuw>bWYiJY0}yYD*-F(PW|yWIe*jV<ffVxgn(aAXnr#MD$HrFC!RtW>{g0=UbdX`!vfZgucgZ"
    "d~M6^NNxDskp#@mRY}W03}bMhz2(U3|J_?2@#p2KrujAu9ZpZ`B})pBd@5X0=nKBkm8Et_VM<GBOgnOf"
    "FLmX)1@Zs`@&p0&h@Z_v{b=TCPNzBjZ!)LPVF+M6<wDp$UJ2~&SG3*;ip`$Tw80^$f{RI5694OW#4a+}"
    "!GQJp=Ucns70oFyZ*ym?M{n{NHv%Mwk$MMydqu_th(_einoRfxO(`tzP**N{Y(4vRZJ)?w#AR_JJauCi"
    "i(LDJ%b-^NR)HvF=VWR~cM4&ZeZl)r%HI#%Zd6qT9LkCUf!qkw7pq`vCF&2`A<~wQW9>|0uoT%M`g?CN"
    "#PdjQn-S6ACPmlZ_Fs8Bspe{<r^ro;%6tD+xZ9i4aH~yl(2IuTNnCuz0_}gMD3FlZjz>>sfAO#iOi#t-"
    "0?od`g<Q}m^|!tSx5)YsUT5xNT8#5Ah>_A(KXlyISV8NqxLH=(xyx<ih6F5MX>=Ja(+?ox$oIH3vr?7Y"
    "i{io33Sba51^&ilIbY&*xKj1<I4=J;Nn^&};!@ZgXg*pj{rI7{lw5TD@dMEt+|&@=><^#n79~QX@b=yd"
    "4U9{XG6`=dzVJ*`2<O-uFFW!hbozk>UmTcLG5^>$Sl<1Yp6`|?oj?O3-3w1gh47IQ=F9U7PxvyZF<9qE"
    "akmdX)hS3MtHzc8!gFycT5i=#Z}LTGhXBzdr@8RbQ=O7-#T5FK%=vJgR<OMMVV`Yaab+HlRFaGTEyiK-"
    "zwIf@27v#Shug(?tNXur_ukUdIZ_ewb>ya~OS(?pdsx6eXVAoyY(;^AyQuIln~u&PPf=>2OHP5P2s>dh"
    "RclKyh{8apD7CP;BpQ=TvR36Bw@wDkqEYZf9|(PuF>dQx0|0CTP^O@a5|%Z;v214aTg}mO)fU`9#58yb"
    "Kj%`I=G1o$+lcv#dem1-wN`xpds!;OxMGpRLM9~{HbrHYO6XjbjieT)S#yfjU43W`Jq+}lo8DhGJZgQL"
    "n@4(e-xkV{wySR|XgzfGT$kVV!ai}Y`nIl~lq8!+UHiWDOZDC4lmM>3T3(Qm_++kCaf4bi;l3pIiz#6l"
    "hcDF!)<_#nH2FgDIP{xx1#dl7m1PL#g&`Z@^$d7w#YtUSnq~uNRi-2X3&vMHfXx@!AJWnd)OM|+*AC!w"
    "!3XF)(3H5=8`z=fjCG)4Y@qie7(Si}z)rbSFgYqK7+u2TgD>O<0uRRU1S$H?13R}>^j4eO^^7}UK@hNv"
    "gz1Na_+351E44#?25Prd6&JRvxE7f7*E}-^CEDRrisu?IP-?1h+y>hX&xyfzJzqv$9D)oo2L{2+9dhzO"
    "Z#<Cq*_K*SUa?l?igY|MF@Wcp)0>BX8PowA+W&w>;Fh^$Jh&&SszDMWe&l4{!0e^eV!J_Z;3S`_{Lvx*"
    "-XIHORDRar;XGZfH#N89q{1_0O4UnaH=Jzn0M92>aa%AQI#v0qO&(5FX>|mezYP5p^4U&H#SGgiFr)J&"
    "w18(mgI6}+79gqy%oMs0!it~oY_fi)X7v6uCExr^TbTTu!Xt287H3PY`V2{YUMoKT(t55X;o1agndfIP"
    "a5@J`Ni(qKA7JTK&iT-kN>lA_>^RW}E>Y2GU$f=co-0Ei4)}vI!)ZSs;su{*tj=wb!JLxh;<F`&?Yt>q"
    "wQlLyNlOc9;q$L`<8x6Gp@E;j(~mD(<$Cfk;>@a4q(8j?d4{Td1d=hZY!v?+P(hwizo`wC{|&bXEccr&"
    "Gs1jU-_>d<Tft{tY_a%fQ<|Bg-hH-}eZ=Ygxp`7_a`1UuF1Fw0iAzNb5v}k8Nx#JVEwX2HKp3Z+r5*sa"
    "n$5J-P%|C9)Uff;SHIMit(TVhB-w%>wdG$}ku~fIwKj6QX4%Mwb=f>?AahN*;4?1zUhu0knero;1q%hD"
    "1<3*M$)AiQwv`mfGr1K3Ny)4^r>sy24qq2A&@c0MmNis^7Z%)W5HJmw+S;1LxsiT0b4vopy!2mrWb@2E"
    "a;i|Aj|3%`Tr>gDi&F44i0>u2vlsyhoJ;ZVxJslQFge$3j-%Fw*UlK4(}b@x1{o*kb2V6at~Vf=4}eo}"
    "BL(1}TFHzX!-p#s?BbMWXBqU%MNPv;V&#L)SDt<YTrVB{BLJ4x2)C(1g+UynYnm;&RH4~0Y3h87(i!f7"
    "RQ;7&IZovY8q~;X8cLK#b;!mQ)V=11HjRQl_(goh9oUlA&7ugfOTe#mNwvdn1-lVENL8A84%>UdM{C@*"
    "E9gzLph3K9aM!x#5Bs}fBD72YuXQ67_1dnbW7kbpMTz26XLwgciap_lA>^R(1QGZZ7`|Muw+?d-P~r1G"
    "o4T%GX^r(G9kdYgvf(|30G_N4x-w`9f;0=KO>TY07X!q*sCkt#*_3f`tlw18M=UI*?TuYyJy(F48+M$c"
    "n#}Y{#dB|pvzL$KfI$<~b`G84YerLSiMrI*Sx+t0#+H(XRztH%Ni@x2k*xT6ND7xYMW(<;yvY<sH<v8f"
    "SC~g}knADcIl@3^vL`cN#uYSS)^eGK3FUOdjO4U5m#SD%zRQB;UhplW>7xSvnf8O<aHO_6Zru~Idpw7x"
    "Pnz#nO`lBto!23mbMd00-vWm*;sI`yd7>BIsK1O~6*sE*E>r4esa*Xxmge-0UBSN59LsN@0(%fJ_9RZh"
    "!pao(;Kt4r*HY5UhHB6hODY7@nJ4cJFr2ibU;?>!*D3&UN)BKLiut&k21W?lLqE~mJMis7=Kt*q8F*Iz"
    "8Pc?<*~!|#LZSJ?NZ|Jt8ChO3OiInF1CC(QmX5xJ2E|3X9QJM52+_FxKGS~0zo-IuhK5oo<`e@{iy{@Z"
    "hK2qPiwYb6#pt>qCgTpa4uj)?=14ICyaP%GgmDTY3kg(rw#@PSebsB49)CIx=ufkrso4{$!dcZf-%hu%"
    "-Q|&zPVhrhZD3E6n{N(#QP}|-j<laA*I{^<6@;Epm&2f6thaC8ym=K0UFf-#3%KdU9@Ou!GlzpphX*k{"
    "liSep%)wi+!OvGKpKJ;6nE9TZn?V&$WXJo^z9C~(miEbm^i+7Gv&rF8oYfN6Cd<PQ?x&=m(yWvsg>7%K"
    "q-%=3rCp=)r?=vgtCf<wzP*)Y(*%*Ci&%Izi^9JX(eTA-S@(c+0?{R2ULIi#^02D_(k9B3m9(`WM#uGG"
    "#+(xiWG@7XEFh&a6p9xrTbip<tzg$Y4iY!L6d2sKJchP64vX`=S64KRdylToz$A(K0HnjRErOFwsvcM%"
    "RcHZAwf12ub5Te&ER<J@;cB@uC8wB?fkdT_DN(BxQlcQNbIba`>oKyBp9QmQ{iXeD1MT<XI;9K_H&tk0"
    "@e!BM&sn;+nf1~;Axd4-p4dmdnKZsxn(R0dwmH9)5$kVZ8!dSw#|0LN+#+b#?wbtg>0?UO$YPP`JcFfT"
    "gLM75DKj?c5rpu2H_-C$X0fbUx?ZhC%m%@bc*MaH*kd9bkSc-3v)rwpxSW}<V91|1y%3yh*Rm<eng$Y&"
    "ir<~XSHL5X5mI9_KNdlJAp=F66YOfpF>&68&8-KvETs9i#2N}VR@Fi7E}VExltD@lf%#stG`ye>IBZxj"
    "8#XnU{0^^N(H?{nF;GtI{BZz3tF0o<?8$o8ka_7sETc}!?^~9DH^67X_XyH(LE<oczBzxGlP3~}pFn=I"
    "PUaPJ)W5j&De{QS1%d1<t!Igr5=JHhq?%lkO|F(C)6yT!d-@s7**O<DlP&K|>+eD2ExgQ&36P8UF(D0J"
    "%w=o?>x-uQS@RbjWN@-F#>uNx%Q@^{g|)|&Y$_IJLAsM%JuCGSB}z?`>Kq8TUF2J|#=LBvWcHpLRxO=_"
    "usE``9i9U-wiy4_(84|E7m&2eHH*B<R}*MtFBUVtn*c?C!!)r7%;qJFhK80jo9J$_Q7wp#HJep!>V^-e"
    "nvEf^g%>4%6qJm)G7^IMJN~8~ee$n{<l$VM+G0y0ubMTFy2Pd1Fvw<NpVf*4VURwGzYGh{OoBeELKF;;"
    "V#@OwRuHf$#*5faye1vM=Ox>3eFo-}sy3@;OD{7}q;$+b$l;5n`A%Z^nx%0TRp58UADVd8f)kvxEfp+k"
    "Be?+0AP4wxMr<_e$pV4-?3IL{;k{cXjgW->m&Egxt(BOt8kYF!Z@JL0CqL<OJ2HwsH7Wt34T;2lFW|FW"
    "znL#-Zd~f`&@pk30SoomC1A!^OMk1R$9N>{Ec;hd5^vR)+d#X#7JzEBf6XNE<X6rmHg#%I1|g6uYG&#)"
    "5MkzgFPmJ;B)n{FOP?T(YPPIr*v@4QTy8T-c{M}9z>;~d5iB~Sj+9(2n<q8Wx+dBKFwhq*3W$ZOwoVt}"
    "e&OF*R1n-vB*TVh03>1VDERgxlV!QSLa!9ADTR^!50cOHV+GtaJmE%29hN3iY`8a6im@P5pgc;mW~8N|"
    "KnH+`&^|C?X&Fs8NC~l2Pb<-9DE!{XBIy>9MnlpxTVO*o)s|gMl=L-5Fb#QmjDQl`g%<A(UWXA)t}!fN"
    "(h!X^ky}WuVOVvcsJG*V!OzDBF$>E}RrD6cmC4u^a!iYwc&l-yXFAuBzT%RH(Sb5MJSbW!2c!6PEJ_WH"
    "r2E*X`WCk8JkHz2jJF`5kPnJ+!#WnA7Jn&8tSq%`GM^h}ye5B{8Exy6Jafbjl29FeNl40^U;qU&D0Ix0"
    "%Cr+sN|2uMx8gyaRF&ra`${cy_=-;F;<PV}00N7rua?y+^-`wY6;Qld^eFP$tEC0*Qnt6qL>bj54No}X"
    "Mct>RiUJ>X)xZGE4BIi!mksMufW=&3!E2cRwWWDB*Fm@9)hzTjNYNg1Eky3xSAPA(3XK`ABJ$G0Q);T1"
    "!GN!=NU6tpNSzv|31N*1FGc+2jH1H6aI)s%n!-W@S)Ho@k}K_-DpU+F>r#{?%4<jpNm<7y9Y^>jZa72>"
    "L73r(3=T{2)o|L#Dw~1`Pv3Tm{#+cc$d+6Vq<F3cW>qb-npG^3f`y*33+44H>?(x_IH^X$dU0C(u&X$X"
    "tK5OIWTqR(^08~2GGhi;6)}f9C5pfkMc7PE)kah(Qpc02Do^UC+k6T0_}HmYSapIrrzL%y8z8p8!yZRG"
    "9H3y!c%rV|z<Y#Ix>06GBp4FoMsf`iJW|2X@0w2VZg3LRTmtxRt`t~pQr_Q)V(<nUyvALN%IUnJd2^%b"
    "unwsQ+3L--s8GzJ)beXsF@IxMSHM~pL4gy|MAG0;R^@a#?%Yupe^AqSl}r5mlQ|ZV_GU{yl5df9V~TJK"
    "pQI@{!M~)K;c>b}XWBY*byde?559>v+}kp1oF0V~Cx&$;S)?c75B&vLu}wpTVD(#8p73NwEeg|fNQv>A"
    "D)SBVS$8_8E{aM8Bu_hEnt%vg`5nkG4`>a&w8Z^>g@(^)P`<)u$^-S)$`SORs-!LGPh4lXJN?<@4I3n?"
    "swq)VQ;P?q|M*X|55fH<_dbmr;`Z|{YU)w2je=k;;63gDXk`@CAL4^5Mpwk{vMsmxB1aQ+%}(mr8xuMz"
    "C(FRtunCcu8a2E00N;x(*rp7KtDf&Z!ss7Abf6LUNV{#Vf|otAdMC5-TKlYs5(L~m-6%1en*FH5ED(@&"
    "Fadz7h`$JuN)=^pLz<K%5y;w)fMB(Thn@B!Ladv01XY##qLvY&R;vK9N+Q6p!dF$ZiZFHqTkwMoh*E*r"
    "5QBKG9bi#NM2MxyJVfXDs5b_d-#|&2h9RqrJ33I!T;XbPimH%9T7?)~M*!;-0)hno0HQ$xT~YFw?WQ!g"
    "j^GkH6g`5bkEO077$h@=bSI#iO>VbQ6P>1P-`75Y{#0>UKIINCJcWH12$KVylpPSji^E)syTwv>08x9e"
    "R1placz{Imju7R#SuF$NJbD|X??6J>nFr@cO7j>*i9LdWbBJmokv)K>gb^%43mw4`bzs036(va*D?Hz!"
    "OlI_a?r%VmBY-9A2=UlPd?q<40!d(wU|2VCi%E@h89lIsT^0DHxDJ$|Bgp=>iZh!GHs375kf7|rOKd>|"
    "*(hDr5dcDLfJlH1AWEzeL?UYk?gyBp#t6(}aHN(BRi_a`B)|v*<WaYtaWY_pDpCIzU=6ae!E>lpgac{r"
    "vstNC6TMDEJG@A49`z1BAZ#?KUa$+8GK}O1cC1#H_;A|8V_?1OR`Wr20|x7|(J>|rILK-~Jz2z*X_5n5"
    "6@7mYc)aE*Mv^vY9%EvydW<LQ{dosdbqet*WA|YcuOes#ta<=Z)`}psWeJ604XURlsnH@_zTTF)&=IB?"
    "nBrW8xp%cxXg(RiPVfpSo9D2(LQbLM?|D_BdZFyDewMNV*c8z-UNVX>PM!%UJkiQp@MGK{5K*%D6XN*@"
    "TJ@XgwG@&=ZXvffzL0a?s*@y}0E4&!vdc!tbvmIUV79rf%~&m>O@}214~onX!z3_72y>}p2zlBFUPX12"
    "%n(5+IRuczf&ea6Oczl|2mp%;5&Qsq{$d#+N<07wa5#DEj%Sn=52%v>JmO3A{x7I)UVN@lUh>GVF6rz~"
    "SMDw#rv1GD${@G2yLY6*#hFgb8M&Z@6{FrsF6g7TVY+EVZj(!Q*Ym2hHN~+ZJpvt}6Vr~*xZ^@{v|2WE"
    "xf$Rt{D(Wlxvj(d#P}YKY4M6YK2QEPF34M}c;?CU^W-6N9q<SYQ`A_wk?lNY0Q-aQlDqn?tdopApzdVw"
    "`0mewj_7O$jkkV|ooish5x6iY8FAB`XKHM$ct3Ro+%v7L3a>Q#y68TRhk3}%TH~4T4DUIkk6cyHm(IO4"
    "0pj6=_ALNK$Z;TEI4y#!-BDBPXRPO1&l_^V>*^Zgo&7m)T-;3$(36u58P)&|Ao<GsK>o+8$<*JwC^FdS"
    "=#x#Rtiq+=n@9SQ2}lAbG>ve4BUrA`qJa@`>iNHDI4{co*Nb~6SE8{!C(ou1zO4tin;?o6q-&KEa4*g{"
    "@Sawob2kCx)o1`8GMPbw-L{SW7q}P5opud^1~|#rkvj)-Ag|qLcKR*&Dtrc^t6?lWo-2(8NtcUO4I=n!"
    "j|%Vi<eR<^b&ZMmjfFOsb?3$^Ufs-WQ||^5Yu`7O+WoYF;SLifo;qa3w(xU@h|Ry=to9QFH@O!nR!p$m"
    "^C0`F^5l7gE+eF8L=vO8cg1{(v_3}5rQD^Suci&{ReVdVU1n@!_+E&uql1#`mz{%900apVF9xB1a=b-_"
    "-Zl1Ql6P*-!B4AdRP}_0qmORbFr7d0R@3p8@tRDk@_dUqYx7-79J}7B4LNNJkMX-S`c){mARxMc2(+GS"
    "lyx#`#B^KK>e=VQ-mKBLH_Gp1=2-bGlw44m6<;iF_vG~}-@bx+e2a{IXe(^Fx4<&P_m+8Tw5wjeF<;T<"
    "t2yiNrSTKQh}W<F%+0KWsp>4oP>oadsFT};bVdE&=ZZRC|3%93FUnQ9i;EJv!CPUX8&HPddbgkgzv&`&"
    "N*r|&@4AThUBrhj;$sKVt+QKYx5jRT-THp%z@IwsuS8yrH@%eLn~`NE(tZ!JoKbGy9qph#z7H0g)4AnM"
    "iurg3+0ziGTj5c7X?t2nwRDLce?^k^{zu*4w7vAi_q$J?(E+Cz`D^7@q<gNcIex}J-;sf1GVvyCCGvTo"
    "Q!JtbJd|)1TX8s7^Coj2xYX9=^34W>x(BoHNb;YFVqhCX7gKl9&e3KSp$B+&8^hff#MK-hs2c?B6)fEt"
    "Be%$_7VfFYt;!-4I+KixoaqAXdAp5r=x*Bt-)YUcUB?fP>?5!TF`}u=Jc6&x9J!vj2#_S;KjK<$^g8s<"
    "ePVX*L4HUb^GOb%NXhHW<el&;h<n<eQI!x;R~QC|^bF0bP%z-ao5lIsf2#qWdm(OUZ3|#{=~b|h!)gob"
    "S#$?f!9@`}H`!%y@VYe~@#n4lxXHe`K;g+X9ktFgALK6!_H~SKwdK%ai=~Gh>+BK#BjbsT{69TvI}ldq"
    "IYI(fb%I%iC|A3Itzhh;@KU2M-`>9Y_J$0*DET%@#^@M-6w*=hT}ZwU$qym<F(iKp$xk8qt0dj;;QZv|"
    "rgtvT$>pGTb#c=h3w$w|hE&`O1mFASAoQV?_rZ4(p^vS+kFC64T6w>;@;<flK6UbrTF|=|^ge=qZPoH?"
    "tCn9|wfyR9`K@<$+q)Lv@?>(=yB<2|V&aBp)cbOBeKGj#25B_89pCgW#!(UUk15Hk-uUMH#8rBAJL*Yt"
    "dU0}n?Sb*+uKmKBi!=Y!%@_YgFd2Umf`9FTZ`+{jttcS`y6fEx&V9uKVJNg6%-bEzQ3vzRKlODoJsDlx"
    "oE&q2zweru5sdFg(WdT6Zy2qUyRc3mdGzK@lzb=2cSn_^-usdtqSRZTI+D~!pZn40evEQm&A)zdiBFOk"
    "ocP4}<i@AJeF({qA&I)(Ou!+GLky3!B*r&B(JJ6(2_(N<OmBLUzPlI?CwJ4gZ`$xLZSYeE^xgd9>ev%A"
    "^3}9f8&s8qa{{*ydGFaIP~AIc>i&r!LFedwb4xOrxcuF>tJJ6HhJ$ahP9B_u+m3!V)CC7q+db02{oA5l"
    "bCTkd6#wrd#bZy%I}Xk4B4c^TVW9d-WN}zytH}o42Q>xrQNUYF9xlW}4uuV5>ZlwKVb51gXT1;g`F6v%"
    "pGZ|K&)&cGZ*x)@xfa)J7r%mSaBFcjhO{~~Jw*6CH9F6FIY^7_RSoF^05JLR+A1C|i9caN<Gn2!4uUTA"
    "L+#SnWZmkG{6h3VSV(lek;T<HxiS`q$bBU)cY!OML%ItO&BD~exjQduV`oN3tK?Z{<H**IZWQ9wkCAH_"
    "v~g^F_x~Z*D2*R^EoR@h2bpCAf$5Df7kHl`0t=XACN6MkpW0CS`40QdWNAR>*fCd5EkqH@$tW1NW4cuC"
    "XxN8#k?Unz;<W_OMJ{oe7-sVy4^Bg6|CdUr)?vtwM#}f%Ps_b%1tAryQND|UcVi_vd3dO_!_&Q3O5gKP"
    "g&3yW9OtUgOA%!Sa?(FjP1lMtMI1>HM^eO*6mcX)97z#JQpAxIaU?|?NfAd<#F3vDafHrBkd^u8A0XbA"
    "xwBrOn_zszS_cChl0eV|28~5aW=K!ysvvNLIBz9@NwK%gbfZ{##-Lc!up^Cp%N1u1<T4q%H?C`+O%_Nc"
    "`uBE9Kgp2|4bN5PwE#CZC(j@R-s7Fcd|#g&DP}Pf$P}KSPW56fF;>_NinhvAc6`eGc&~x|TqIJ)V7538"
    "69jMvYj>#*5g=SwPnMQ~Ly*&B0c;tHI!1w^>0I<1403ds2P<9PxXXIe96i0<^Wq^2j4HjnsawvMdR5i%"
    "QKRdTNS2|nOo_&jxX;H`!6f1$dwcYWrgXjRm-1Z^fSD%nJ=v2R#dC8wIB}j5D@&@A@n9-u$1+Qxw6n^+"
    "rzz?cU?d9Y>}oQ-_ycRnKCmMJ8V-<J$x|2z`fr7<@eKEsVMnAX|9ZBCf2?!XNL`a#ayqH=Mww)Ru~##F"
    "r*oRiK@khH6uJfs4=LH)VR+Eo>gNqv&!6NvWZa9Qm~o`p(|E1JHq-zrG%0o-4mVXvJQXb2nyzrih;jFP"
    "wb|QU4DcGsTu22T1xv_;n;|O*eUt-&!V6C*9>g^+MHfPVjZkPn=oPQL<tciElbZnkE^1jvRTJzgrw>6&"
    "4zCRi;haz-D1ls^!Vi^o5-^xyTXUS?J&MBf4(Mt0w~->>5QP2>zO;GR2JIqU%ss4Z6yS#BJ5CA#aPXJ*"
    "dmY8+x8A=Nds9|Vdh^rJ5duSFLuHiV8bp9^5kb-<O1qcJ)Aw!tO${_<*6=Fn^}czSoCabYy>HGY5><+)"
    "B?ph#`q)=d0b#A8oS~@@hffYSW;$1HaC{a^313WEH!6=<lu%;I=9p}CUbeHAxLN^Nk>N-yPnZdo@KM@i"
    "q2O2wIg?&gN`SP*#h5$mJv<mumAjIpp5dn6nQWo!shQ<uqvp#XyNe7-by1)`p_AjdX2^|{4pAZ4DY$+P"
    "SGF$)pXe(Y0anB88(30uUz6W1ZmZOF0gF5{&=1B^pNt=n(Nr#8+*V?o^lsSS%7*01s5$lLNo@vonUhm;"
    "Qdn~y2SkV_*D>ICkX+o2CExWR)Pa&y;J8`p5*R3#ZhbX*9_^5qB;XKZ3&U_*Ea`A7+nty{Dokwj-m;Vx"
    "m!*f}vM_qTeuOXLA+eC+279c0w=46!R-5oBmpYkxgp=YrkCQ|*1(uuc3aJGR*F_;y6EmgGKi<AYqa2>s"
    ")p2L>`|Yu-(CuhT&rQZ&RU_O*q4t!VHr0k~!|6@vC(>)Zfe9c4DM21;mmXV}A`0e!+YP6%8a(Z+ud#l|"
    "ZC)%2Tk0r7ID{W!`rDJ|4ZC`xYM%|A!Tdpq*RQ_H@1OLGr(0+4b(4((qUYFI5(P-ebsTNKY^tUA!qA5m"
    "yb!Z?R`eqEJ;R%TXx|hvfC;MtIMhX@-*(`m4*aeIzwf{wI`GF1{7VEwD?3d%ZMPgYo&fN{%Wf~mmU>S-"
    "U}pC9a|(=I7C>ZgfIkX|FWSEbov^~LK9y?>a<bLA+wiJgh+VhR?F=`a31YE@uTY?R#G!6sQ{=RJ4!H2Z"
    "7BPHL*>~^W{Q4@CxTu>i@88lhx!K6wH|9Nkd=Si`A&~^Cx_}EO=$>Xm5#o#ZV|kAy-<g)Q2OxDcI%{Py"
    "QEs93l)5F?=@II_b<_};Y(5UEI>!*i>b7yR1+<Z9J{ZHm_979Ck@RAVzM0^w1Wzs;-7MsgpL@F?1|>q?"
    "v$soKa>N*9h>&Us?zNzZWOy7fJ*_eT#|7@)=?ZFd{A!hV2ORp%shSw$AM~e~M4K2#u1{;A;sMN6u?kRA"
    "Z9PB=FT7fv1r#p90PzQKAgZ;|D5ZsfmAGmlu%#YxioSu6Tzkw#ALJSjQA_~`;I`6g4RN9{|5`{?G57Mk"
    "1rw2LVNQ22KtEbAEc5`wmQkO#!7m;Z>hEEUxf%ekePRszS&n@y^NeM!Iv&psDfrs!b_Q`|F6Ux88M0<c"
    "QYb}_DyN%w#rR1FU7rq)J{=v&gFMCCC1PCMkQm=;2NFlBk2<xTJlvr}QnWNEO~x(^ZNZ5tikXsZ1b4H9"
    "A(3RGC3UB>g46e8p1oo=0af7=Dz}ZS{POA)?mq2gCtP$pMaOmrMT>C<3#+t)+i9k^_ZxRxde0}AJ+BAg"
    "lr#*NPR~(B;Tar=tH=Ymf;@18PB`lbg{H~bLI+Aj5cgY>)HO*%hbVO~XQCj~_-hIRhb!40!>;-rcxEGD"
    "%tlKNL|SWXQ$?t24RfK05L2z#>u^96*+CoYHj+#~x+u9V+`_WSSbp6wC7om$<|9hftf;I)hzb@NX(S@w"
    ";|>L^l)tJ;7F(Dj+nwY)n=CpU4x1S1p9x1zbg5}wlEZR_fcbYx(o!?vDhrlU%=xlN5@)?8<x(xRc%(>U"
    "9V81AF-n@{VKVM&qps|x*|bqkUTkA;+KssPXWvdyLgE=JRot0);YQG}fK0L~CpyF@uJ9eSL3JpxO|E40"
    "BF|$9%!d!eSh=Q{!dXp(XUaN8#HWAmd@#Ji^J26YhVw(*x#A)em?UIh84Qf%!ReFPM2C+zYJ(BPY@W4n"
    "@!NAdLmnh&t=|kdH>4pmj(Ryq{2P}*73X|Qru&&HSA8yn$w9!LamYzdYVFV?g^}5mK-V-3nEI+Q7Ayb@"
    "er_Spkgbr^wf4`ly<#0?5rCeSY~;A*n(pyDy~db+y*aEd#Y^Vo8RWKeIyyXUzJK4I%l&_>8rZi-R`>?R"
    "+h(bT2B)molo8LG(^iaW&LuBz)?^-{A}Anz^TaquEha7Sp?P>f&k3RSfQ(>F#8tE#f-Y~p-6vHgs}1>p"
    "&=s*NMG0=GYtJatnUBueO%SAq`OLwCC`MOHn|Ge_Xu;gKEDhYb(8YS`SPV$P>O!4FP{T@3C=ZPe1AMYp"
    "Cf`@kU-;p-@u&b^PFHls28+=XEXa!yEWqT4D`b;5XS90^D7vyO#+(4cK*J~Z_K^;WPE|w_AQ;9iGel0q"
    "yT%sNY;9aQl&e<`cf_}KK)43QNa<CK>NLoUhGI_%C^?XTlrI}Pd0TeJ_kNGD2z^7Rgm#ABRDsjt?x4`("
    "3nL`*t0k1M4{Gd?Rp(howVxHMD@jLO1tQQ+iV`^2cwngYXs3(9XS=GAdNykidEskZ>S7`BSLslQHkaf5"
    "EpS!~eoT4j%iy4turyXZVgUr8rVu!V0YH;s;0ye`zyx`<4D!mFPe9;hI<WZI7ku@#&2_kkYGxQh-h0%$"
    "W^c|R4{H)6ZsH4iJy9aW9tYe`AwdMif*|mqlSO}LEVq;45F9S1Ta2*+;lhz5eng)vb*mNbVjb`VM4|*u"
    "LYDE5d6S6FD?MId8gh5U65+zQ>@+~E5IPkLRv<j<l%yBYIuCd}!SYqzUW4h23h4_6Mq*k?NH)gvD?o6-"
    "XLoSUxl=%N3h>%%6>%>+{=xgPYcvyDPa?KcbgW_5IagK0b&aj-WaWC?3Un?Gvub6E3N!n%Latq4^N_{*"
    "hu1;jwC{m-CO^`BZ%cjE%h1nEM3h8r6;StN4~J#p=i3`LkNfskevjn$o&3I+-w*QpQGS1s-%s-UtNixd"
    "?}<yOIUn;8FgNAASwH0Z*<rHmR6Sa`(ZLv_VBfAx<q*I_J^EY{v?O&_x->fPtT?I{!Nu04HWuw^H%nhZ"
    "WRA>7ZXK*Udn2?25T|rCH)cTXk1;neH+<cAOk-&0CeT+?$Ay~A*ui$5v#ni>b%)&%iqGP&IO0LT>Wx-)"
    "8}npB_n&<6zWWWY!eskRh^capXXD`wTeCSB)|rP&pQ@_9wN)L#Lv{h?z}t-nP%G@4#Z0zK*4Ebk<<|O^"
    "qS-_Al?aZ%4<c4*==IRSv<o4CzH55fUyX0<!2J$gLgn)&7jMpjK<C>LnET{flUw=#IH{B|V#LM3rXnXt"
    "0?vV(;?TbYvID7T)CA)Pj%-KcG#WsA*g6B(Zy2}C$nMNA2QB3Edaa_gyFA1&sd?YF!J{_#t_{AAz!D_6"
    "_P~1Ua)vhkO}=ez$cN-4j#64>o_H`YvyZR~hlU4iX6qds>a2lMX8WIr)^R{S%2~SD9fZt?ViBURK?IxO"
    "8+Nce1TD(ywuG=<>K5g+dqudl!Z@fq=x%oi855a+J=Dp5w>vOT4cbsl=gTM6&ge8@(3-)F+B*y`hF**t"
    "?(09>wyW;AGdd>!gg%LZvu>^n`{WVlfuIOnwz_lC0>t6f&ey)+5I-J94RD2rVNHeeD-dYOed-SQXy;Q-"
    "S^x&5YqfK#*9N3;pcmh!a%nc?t>KIAek#<Jty*ur=}wB<82ECa`c|c_$4v~_7-&2oH(3a9W?kPdcQDr;"
    "Lrk=ToXZgpqfcHBcrxiG!O6|JOU3i&WM^TXbXVR<Jh4tp)qI;Sjo(NJQQHMeOoaK1c`{1-@p3mBDE;?F"
    "Il6aJ&6&R=;5qCEDCn!T2Xx$McIL>*4e;;2=2Q3k)+gThRKOki)H|Pg?^7Rq>Z4En;!~e|%JFiizPcm-"
    "vLpYpqmb)gcI01n<X?8=Uv}hQcI01n<X`41dFNmD&cE!Pf7!cG&cE!Pf0;*ljDNd-xqr8RwJ@M=Vw{>n"
    "T-6HXzV#`e1XHrbK%Kc?HlU=WTO4O(Zd3+HyD5Cu7{4~%Bxa}fEdW?24sjHr!u%7&`EHrtI3P%j(RQcQ"
    "6|ir69=<B|9xR3o>f)w&eO+~$>^xn1)FuGvRNX;*bBdG2O1Y6a$C&1Y@(aUx>+gWyoKJj@ufz)zLDqi^"
    "OkS~4gTWe4jNJD=--7hu2^2$)IJwQ?A|@^uJH+LpOI$8u;v!bXoCG=3jm&TI``P_spCVq7;Fu@@;xFUV"
    "t-d>JyTI*6#Bw*&vzPvE6y{8d$-{$WxbZ+uJ!|Q%(c&!k=%$!2-?X5&E$FBPy=y`5ThNCV^sxo~(t<v<"
    "pkG^1uLbp6(4YkkThK`hI&DE`E$F-jjg)B*#t6s9VS-3<>2IWcqe1RBx#Qn2?IH~L$o)dSZSpcwCCD@$"
    "sH&}-PV`FrLNP2yj2<R?=@uevw+x3vNRPWl4OkXq(8fB3Z)kJGy4o+$b>L3XPlQhvO_coHkASNHRFy6k"
    "o?MDaA|=gy6qX=BUu+JXLNv=g&QI=<DMGLC?4f!x?2eT&#opD@!iTz=WlW+-m;R08dV6@2;~83JvOv1X"
    "O_@t?r_nYucE1!!R8l_E4cj<o>tP*6<bhYEctAjeV<;yvv6}1<t4Wtw!5joWFrt@}n0ig@EH{7m^1597"
    "bxFM8;vi8u5fC@~%KZWfj>Z{5KfH8m8Lb+EV=*3mDEJDa33sK-IUkt`WUQOE6v)A)#XXz@!xFg4{T#W%"
    "BZ|0%2!|Ew)=BppUzH{_pfnLj_`CbX`&VIfFnp69&hi+H`tCNLYn_FZ^~nc3q4E&=;`6{J-}<yz5fBiK"
    "BkkeF12x&lILlp+gSPq=>JWaFI-z|UCJEm`L_`@dz`94%)tfOekOyuWC7pSsu9#}i-gx(+0!EwRbm{5Q"
    ")ZocR_p?kRmDV)Z+Lw-0TT=}7>eIQYxg!pP4jg7%4}}*tvl=g=c`)W67`hJ7#`-N^Y-$~}t*-Uo1-Nm)"
    "=aXwk8*aR+=SEd4y!q)s^k-A}-B?b<C~1clo#1(JK|_=0Ej|pj{gqE|BH~PD(HoV8Y40&b2XPaNM}P$3"
    ")7OFo#J8^0c(fDN6(juGcQWbiott5|F$KHbp<uUN3U(V4tXp)TQ_XD|A>8Wm@BHF^fd{uf?MX37#>2qw"
    ">})oSh<2pT)^q26FMIA|-raemT16%GY~TgLyRhm0;eH?dn)>Q~<KgkP1`N0%`P2RCnBx|x!-xNA?K(<c"
    "6cI4-TD$nAGgLGbGcTF9wVDw@p4-i~jL6TttrN=hf<vAY(D|yFc{Ej^nwli%EPR7SgOT6X78atX3LY1~"
    "bm@E^Az*0w3eZxptyMK|BE8MJ@d?`8U84&-LkCN-ioCFO6*gknc9trC2+-dfw3;acqCy&Bys8<#`U4Qb"
    "BD@>p3oOvrf`e&eo71%)zb$NF>sm)V&fjI5iN>gu_$2<B${!68R4rBMW@05F!v(CD@M)ywRgCL2zJ9VD"
    "Oyfg=Ahhj%*R6KPP$YVYPXloyS9_4p%U~CYFdTM~xVQ-0tx3!$01Z?sDn~(P0ywr2KwFE4?{~aGkbQ9*"
    "g~y9xI(TE<9!tMBmbP>9_*tz&K$mKTSBBW$1|jr@M4*c?;LcAu_Djn${&fflgJ+071Wb`tXy6(`!l-$j"
    "ZyiWpt@y5~L&aeg1hF`I-W*3@C$@rQkW}A#*&T3sa~4z>h8atJi9hKj?rejbYuq14CpRdkjV8m3(~Fbq"
    "Z=>E6rQhlK#VMA$9bXJ4!;^2l!QkZbm}~MbAjH6xfl3beC5r+Xl!~FZ9q>&D?&cqL;CCJPeFy%~fj@TO"
    "Upnxo4*Y8y?!5k})7+y@bC0^^JIy`nG`Ex8$?f!|)0Iw7Ivx2nT+sEO0q4C3M(R2Ket271N*;4a_Bf*j"
    "hNomLkFC$VW+_@AWQ;uUN0<PAxWRRki0obc`tlgQ4w$vw>$D$m7d!)YDuF5DipI7Mm&>wNB@w>AZC{Ez"
    "Q0Vvia9$JwH}=ZnOfAWuMAu&nP>C)IxXCVx#epuCeBL1|u#<sinO)>=L2Bru;frlPyh{tira?ka_hr#N"
    "$S;QMfOd*7o%dv!L&onZ0o=56%-qf<+qL_ax0tr~hsePLdy^~%YU8h+z#PG#EBM9Y92`%yP@<eEZlrp^"
    "<Pl2!W=)9o+t<J>BSxwSnYc1w`;|PZPtw!JMabeheSK_gI|T7Zto<-KwDph_pAjO0T+$;)zD5e|qW$$R"
    "%D;DhXF6l%4$v+^a-t)UI6nlGLAMO0GIcxmz(e~BgQN`;a~mV?owJ+1DuZFUNA>b2wXImN=^~33t{Q7C"
    "7azrY&XOXup=XO2;hzy7E)21Dp3@_Xr&(k(!U%EXav#jX<xstIcQf+RBUeGY2;7LBZBi?fe5W|XeK0L!"
    "#)1q6r|ddt1S}^&Xmuw+<`^N_WA|k6*#V5CbJ9Ge3%9(SohhX}c&&3H0lug+c4Jo=@G>-Va*L5)A29cF"
    "he#YJl-|iKUIIN?Z|W`Dv^(Dj5#l~r)w^f;n?=_KToNxqF?$(fQF7jcW{WyO-?N3?2`mNQe*#2>!x^-p"
    "IY^9SDeZlmVkK@rA}dLtQB{RTUN92=0uj0PW$!@(I&~8@f^NY=Gb=$5p=@)c9v!o$j7A@AqXNXGf|Qhq"
    ">cmU;E@m)~eJXe_k5FYMId~in<lea_VI<y_@6^tk8lf<VK!KOIMgdE-?cY8vHE$f!cDW2j_I#|}Mx8i{"
    "IRakgz!OXQ+RT@fymvhUGO1{5aKlZ<Kf$uJzm1#~?BqGuN^JBT)h2E3m-dNV!*nwu3q}XpJ;j0@W2+tA"
    "EN%w*AI-J9r^A+DHzsU1l12|G7_&?Qk)VPIPwHIIl3X-K?B(>dwCmfOf%tm)lP4=8<jFDw165_EouezD"
    "2y+ua*de!ZfqU-?E4rQ*VZz<CxR{ftVhlPXiD8+@F)D)Goq`*?iOaN`6Rx4PTI325@96i_fI79PY;oIS"
    "z@xJWu|W?=Hhr#OjbZjq*52}@yrSaw;`xiNar&z|0W}i;r2#|E%sM!6Y1T$gdA~%b(D!l){(%-*#Gsw3"
    "s&3~HD~OhQ9W=T|x;S}wpun&H3F&X_6G#v2dWH;Lz=)nPAgJ^9c?VY$#RJ@_%A%(bYGsqdU1rMe@Wu?0"
    "E7yfK21oV*2oHNWb2(!x)F(#a^|%)5s+6z<bXzfYvvSw_7P;@mha95qdIHhJX|Q8GvbApGYmjCq;(z9D"
    "kMkD54ODS%tNQm*W~R+7a)`z@nOH*H(*k(}j-*28uxLFzRS#MgN>s>S8slgKkU@N7%R5|840<MoGd8^Q"
    "URg4MI!;ww7@8_%W2YyD*R3NK-i@bW*Rg);P8^;@BYON&*>+n9#Vl6U&Ox)u889yqql8G?Y%a-7lnenm"
    "BjsdtX(X7QxA8ZvJ6n`T4wQrq0t68Bc3?ur5s@d>BKWfFeY;d9o4B^IvT0JFm!?vSLAb}?R=VQp7;^Tx"
    "eUWaB)Vw|YxTMb{zYm&Rz~teP(^9Q9`uRkkG=7#q29+Z!7~z0*4E+WKxlWj`Zk8~}i{){IM^``gDaPQ6"
    "Ydy@DybyI(nvF+e^X1m0?=@i29Io{^F(T+x2$23g;(iR%xR+uaPueIP!nu2Ns7F^kc5ovY8*Z226y@fU"
    "XHoVvD5cnO7ZHI|^uSRb$b$_yx@JJx;=I?pglXZ)tbglJtPuz;a`->qzGWRpcLwfnE=)b#tnQ}QVM<b&"
    "_R=NPEwG6u4Coc}?>J^rg@ToU7(00H(-KhV0kuVAuDu=wffna_M~;Mo4*>$@-V_5}-L1#dEqxCLUqlSM"
    "eVw7;m$HL`-2@hSEyGV-E@A>GZu^`Mb~mGF+nqb=>u}EdPZ#E^>k&5Ve&Du~Qo-Tz^KMDn`c=k+m6`CJ"
    "{fUTK-k>D7^L(Ilr+5=Ic9aC!#I!gz8R2~d_>OoO*&M|)6Uoid#E>#>z5=1FIvE%{PNq*ght+s3+;Hs3"
    "pCHhx(##EQN8+VAWO~O)0d-MymxyFco(iNaqGO12B0uv1d98WuI_RL!3OJr&us)%g+o}8he%_Ju=NPv`"
    "AYje2Aju)%_=|~?QqCS)j0-}a!QZ8)j4@2`wQv={@H_TxZzhcG!7TQYbugQJq8-d-gMs~dCAyb*Duf^0"
    "Tjoc39Bgvl9;{9oy1xITN~RkzE7+SW!o-iVZ_L4=xy6Xej;=s9dkUL~efho9?a;P7jr?VLmpaqnd?@(T"
    "=^_K%egyWBaBZyppkp$Fn~(OR&O1*FGYvP+I&`zG>2kz#9FkG_@VJ+OBHzQo2{8J&4Z9RSkGd|mi7*D$"
    "TP@7ka<%>~UX4zR$ho^GSHaA0QHVdxb1xxRhO)v2$Ub^Tf%$28A7i9USRZ~Vpl^6B9)Gl16ut)f)VX#q"
    "lNvmu$ESPn0<Ni>4P<IKVAt}}Ii8*@Zo1MkO1J3Z6GyS4Q9RRjt?P2@ogNbxPK;ZtEwo_h{FL`FULXET"
    "csWHR-IhOWKcIoNVn>h22DBP^zyV|{cW8CBOWFM7;BM`C&JDo6EK@+PoH%xK4n5?YsaMRFdB+<;H4E~_"
    "p66g9q9U3X>AoCTQ*AWWkHo5lrp4OEw6<?|hda!7r!nz+$L`d=|3Bo>^{g@I)b)4vrjsJsq)0X?l1++a"
    "lOoxqNH!^wO^RfbBH5%!HYt+L&x>Tk&T1)mC{hA;#|t#JG<48=m92-sj?=ouB<5a$#F#s$+Iz69>6g5X"
    "`NOBaa_U@*Re?{BMhuOcHQBOO3|=j_71~RMN+OI@2J)Y49VMYE>Q`W7p=;i+PQ=~frQAM+`W0V-E>=x&"
    "bHnvmQB)=&B?&1>NJ&CU5>k?ol7y5bq$D9F2`NcP`6)t*c;WsBg%=FAyyyD4S1x9>ojqSef~>yTLUpj-"
    "uK21E#UHxnVioOu)nhA89X;t^!&kfIU0IAm*O+#uxhm()^&N+|yIR`Xa?UjTaF85Vc`NP@$MkdoPMm<^"
    "qmR(Sp3Kl+l=J7=LWaPaWTI<DZj%5+^z}A2S8b=FxtI>S91iuzVMW^+_hgw{X*QWgPj|46rYj18_5h-x"
    "Do%~gNr=cX1g5F#OS)&?Tid3jKLl(CC5#h=o?GaAz|^ew_eP=PBJq%fpg$4sJ?RQP?XY!s-z-KjEi6Y-"
    "nXjgFbllH5mLNq_DGRbNm&=I*SO?`pgKxq^PbWIai*ZvgMn-}!0{Lq)x=N)z^trIlk9hl+h6ZR}Z7$V{"
    "AvUy<_uyE<d#+$rELog*0Ah@G_D~H;6x*s+`L$tFKmp}q@KEcGxUa+{&@iJPTu7!nAp}E=!C9X-Yd+-#"
    "v7oP2LsW6tRP`1n64AjEUZ~Ilcmt2<37z&=Xf?#&?384NX;V~mRC=nAvDv!Do$6WHD0Iw>E9NxcVhjjQ"
    "K@FE^d@sk!6-*Ot=uBBx%aO@fE<I6vH}|x(-*wT4y=m*AAqLV6ndj_x^t6N>w4bvlgEO^I@CoJi{22@+"
    "Ivil}BFDo-<@s{D-T;%<5(sqxIn0^QwNJ%~D#;@H95$+LZ%*r*(x)g(mJULvGQek44yLfT9OO!?yk2hI"
    "3(s*!D%@vAXnU=Q__M9gZweSvDu}@lb5U$u)N5_~rE)e#zp0HX;EU4~|E)3e?SN+$rCsg6HE2^cWUnGX"
    "CZ{zM^-Go6h4N7#0o-1)<?kiGp=Zi@sUDcog=xF0*{=|Nx-%x(>^F!f-KEK41QZ{aU&7-4Y?$FxKz(Gs"
    "Q~H`i%mAI7HGOI2NR=2(QJ7m*R(NlQioxQdkIHv33w|NH1sLI)DhkuAWo3^r*ayr)sst?%&O!8LrZ?B;"
    "j&tV4t#ZY8A<NBDH`P$frANBNe9gu_W1zDm%Qh%_K?eW&>C!wf=L;+lh|f<f0|59H7-39NG$?)<rO`Ir"
    "rCqlO;AJ$nB`~*c6#`Vl8UTia@3%E;CYjia$-K7YSSOdLsFOT9SIpkxK8N3((69nwSu$&DdpTWRq&N3-"
    "{w5fj813w9croeJfWG0Tz+Y0JJBjoFyAV*QXXiTYDsR?(j%18UWPG*ow!mUEYf-e7K);*yP|=tO<ZEn7"
    "ppV1gMFD63wpT43mAr;kddL3lu7Sj;{84%PAM|I%Hy^LfM&mRpR($uOT5W+~0T*0zv>X_QfrM<fTi7Il"
    "Ph!&#Wc;r*dJmX2C57o#c)g#$J%I&XO<%F<PF=F|3rNM-YH5X!hPC6CHU^F)GF&-8Z}o{{cO=s#t@9ak"
    ")~oFqUb~{F&<hN1Kx0|!bhY&Y)*)?E(=}ar5*jfrfZ<w58YBYPo=TQ45ONe8)3~5(mbd7F<h14+G{ky1"
    "mo?LkS#8IPrZ;bScdA_1!n&i)Pzbg?hGmVuoqYHkH=!7sx|cOTcrQWNFdI^nOq(^ZUg(6d;y_Yg^kQK&"
    "r;DvDNdh-8Q-mj&K51PK@#YB4I|98Mr5g}+#<tcocA|=)TU$4Jy}@0o_gx~el#TYg)E6^HPf1g^t6^VH"
    "b9Rq-hnLP2bo7~kJagOl9Z7Oy{irzf^?W&$$G^g)S-2r5K$aHqoK59cGVzcoC2*YROaPqT52zWAV7xaa"
    "Al`xT7o6IRUN=@Ehq(zrJ5Hi!7M*6y>z+eoqDYi*Ld3*H8c7=Jq@hk4>ZGAg8tSB>P8#Z@p-vj=q@hk4"
    ">VLY1ns?GKs8OcyFQ`AZ!KKY~jwAzb4tXriP>c<edDOkk<-otY_)^%{HF`|u$Wo%Z<~KV&BpInB5g>^G"
    "Nd!nDKoS9x2#`d8BmyK6Ac+7!Q3P<CeqzKEBc2%X#E2(GJTc;l5l@VGV#E_8o*40;%ZLXrf{71Le0bu+"
    "6Ca-V@Wh8FK0NW^i4RYFc;dr<4j*nei3d+Sc;dkm51x4N#DgauJn`U(2TweB;=z9&51uT;6BC}8@Wg~C"
    "COk3Wi3v|kcw)j66P}pxpUs35ACtK7#Dym=JaOTP3r}2l;=&Ubp1APDg(oij=W*eVeMx+H;=>akp7`*@"
    "hbKNf@!^RNPkead!xJC=6ZvptN)i*EnDE4eCnh{G;fV=POn73#6BC}8@Wh1wOeS1HP^yioRc^j}SLMAt"
    "zqC)fobx0A@D^sM1ATez0=Eq~W4Z?747nA0F+YdZ4^svv7I1bH0S#j*5d_ShYVul2aKJG@pEh~k#f@zj"
    "^96W0jIHGG_Z%P#l3t9MRW@&GEocsrHb?Te@VI*)H<O+ywhkgDHp3u{8MAt-$Rt^ps+|XjsK8XOO`MN#"
    "lzp3bo+m_Hps2VFI^*Wy`bWR<n7F_JpSyKG#_*@PgC?`wz{K_s;mG)2Z6%In0~<goytrYeS<h`r+Zly}"
    "gyE^S%)>lt9AVn@3R`WIi(Yq9EQF9xRZ&fKX&$Jb^1H2Sy_WS)v;@A#U1@3#N<~e9QHH6!*kbceEqoMQ"
    "5ewjYGzKiIjycBUTmv^OaWcoY2j3YwuXtC)NjuWzf<NroPMg^VreGeILY^F$4ZGez_k`2n$rG1iOyAUN"
    "weg@#%?N(vD18i$6weViIj2il3(@2Z?PmD*2HplV7y5svDOenIoWhu5;8IJ`Q-?55BuP^$PG3rZIrlr#"
    "nQ7J>c#vlRP^=;>=b@_A3>PCTYyKX*$YHc`of1H?HFc?SfoRnNS;S2jslA|yz)%_+51$dkF!CqnxrKxQ"
    "2rkXaUb)tVQAob~x>!J`ajI=glk=>FVN?ah_oUZb_<mIQ40dc{<D0(}&P7U=>t?kyG!<th1p}qnnVNZ6"
    "RTR)pOf7kv`D|hLDTqC_^tYyMWTbMng?|)!a;u6ph3Fiwu*_t!Bs_3MTje9C0V~lIyvWQNq-y3bjl6hj"
    "iX~J>6Ma1+sc{M&RCC%T*A#5?M(53<p|7H#znm~Mm^0vAX?MdIZ%AiV9_s#LbX{P)J)-6DSXTp#bI2b!"
    "g$+(&gHzbx6gD`84NhT$Q`q1XHaLY1PGN(0!v>=cI-RVgleKiRmQL2v$yz#DODAjTWG$VnrIWREvi9>%"
    ")^KA=Jb2>46Azwv@Wg{B9z5~ji3d+Sc;dkm5B?K*aN3Cy6P}px#Dpg%JTc*k2~SLTV!{&>o|y2&g#R=q"
    "9N&cOw=*QBP7wcODq@FXQ}(GwBN=!50UHcYOdim@by9@-h{H&Hed6mAU!VB;#MdXjKJoR5uTOk^;_DM%"
    "|5N$;lVX9l27n0<&^a3FBRl@6Opf0l$#I3)W7&?zYOOt7jq%Di8~0C<=4V&td95~t;uo!9cfog@qLfg}"
    "y<tdw>mBvauHU`+hPO_dyf(ngQtN&8^;!Q1*_eCOg@07~J^c5h{EzV8kMci#`0(M!`5zDG=bNSa6kzIk"
    "3;gsc$_55wTj6lN{kR7i6}%`i{j9SV=27J)dNp1FZ$p>Uen3FO<CoBwx51+p2!q&yVNhBy3}Opz^$XzM"
    "$M;?M(4b-Nr=8~!^Mfb;=+ys*)G(%r$oPuy$pXEvom|V%^<wtwbx13^3yV9YT(PA~?sPXKTMt28rF{*P"
    "n0tk{*sqaN@5l1`ki3og!>7J->RijMBA*_O7#cTgx^!AGc(vSCc*`VI5@DpWJCnKAQ4*>O%kg4zu8J%N"
    "GKgy*F_Vq=9N~5wykQHJe^KHUWO}{Gi755S?P1(FPzIMygWNVR%|@OE!fjMh2;;5RYrK{deFX=>22)fI"
    "gyIJ;@N(E1S(Y4`0dW+-mw&LKYamG(`6Zw`Yj#1+c+@b!g+sf0`;II{4QIqu_y+lDW~7LqyG<M52k^!$"
    "p(?)e%`Mbfe=80Kj_KM@yXi1|ZOm!TTiy<`S7g@~Df_Q)cJlot<$dTMJvioTV{Igte*5Xoft;gX4&}fb"
    "!j!=e5zQ9{PpF~LYo6*S(ry%u$F@GjiQ{lWme9R{L){ju0&neluyRAs^Mf-&6T}mRYXXA@njo*Eg8!ZO"
    "A&;3<R7pjZR8&btl~hzoMU_-kNkx@ZR7pjZR8&7vMHTHMz=bm}O->esM#Y>&_X*Fu_iB*YXHBiWiw5HM"
    "qJ4$jhRwGA{F;SO+|oo&jr=<#5g>^GNd!nDKoS9x2#`d8BmyK6Ac+7;1o#;u04>C%l2812;>Qy|p7`;^"
    "k0*XS@#BdfPyBe|$A2b2UVlNm8dX~|#POHBm=DJ<|4JfItaWC%k<KEKYJkyCOnhSE6BD19_{78~CO$Fo"
    "iHT24d}87g6aVv=co@4WjtE8c1Rh?};eHkqJKTF{?UuyX6Nr8tq&NpsgwiL^&=(h0acq5nMO9*?Mh4j*"
    "M3KQ4gSQjUpJg``G_Eh96ye7Os+9PNelB>f)NZ!KR@THQdX5njcpC+OFI|*11YrJ59(FNz94Ck|6fY^l"
    "Rb&H1TprCn{2B95U=kM0BSxm-J4R1D1u^a^Qz2mn9G6V{GzP}OMof_ak>upCFh**D3`Hx;1q#K5dSj`@"
    "G_BgGA+VNfCQcDnI?I?ba}Q+;u~XtoE!qef3P!m8w(4=nR$UI+s?Q-?b;^*pJ0-}SZV6sqHKrJG+%ZG5"
    "L>TcaRn;MCCr(faZzZkg!dE44eSW{mEC=_&Fm@c)C+9ghWflj2dX+Z~>*c}CN$bNzsHg`KR@%>)=)(lW"
    "P6-*vfVgw<tq{@qFl}V3uFi*PBU^QLK1>U_)2;T0xh;U~<UVb~eH&cxZIb(^wQCZOFo6OPk)=+cq!c1E"
    "g~&`HGE<1m6e2T)$V?$JQ;5tIA~S`^^dc-t`{^7hog<}lq;!sy&XLkNQaVRU=Sb-sDV-ywbEKblj)W5+"
    "@!*LEPds?y!4nUjc<{u7CmuZU;E4xMJor!L!3|k)4PYL6GYJCNR)vz}81|kBpwa%$#@N=^O(EwMR|>|Q"
    ")b@g+>RY5T@%o9^PrQEO^%Jk3c>TodCtg4C`ia+1y#CMQ^(PMx6)hRJX7Ta{CkJQ*D#11@cM*YKLIyir"
    "%JJ=Fbru#rvP5T>ZTQPsfUnWCzKlySCcs~se5HJ|xUp1ezj=7zkPRp+a1$M|5W3+4cF-^3@9_mN4E)Gx"
    "4!bHohNx4t5e0q@J~<N}{z{L0CtdGiqyd7z7Rw||-xk%jm@i9PU^Eej<<>;jN)%wn*FwQuu3&MsF}KAg"
    "#(e?y)jxEPvln*jD^=rUqEHpg=*o2#fpD7*khBzMk}t@Blw-gbLla_O3;|yZ0V)=K7GXK@yD$Q_=O*{_"
    "<I>E|F3Bzneov<SB;Foih9V9Ji#J~|$J^WUB_C&KA8lh)G2~Wrwb62~s8ojT6x|kvEa?Yk4)dPuxiedH"
    "B$%a`$HHQe-3i1ew_Sy%Q5+X&m`h)feOeD=oAln&A4*~@qux9EbMg%D$JBfJ6TqvSuJ`obPuI-6^ghrZ"
    "UjhRh^?t!W7+9$HE7|W?rYFCB`5nmbP<~JFx129~^4pi+f&32T7t8grwf(pBhmzRvJ~q6M&Fz1nKdwc6"
    "Y*8Ou)W;U}u|<OqCwzZl{q_x|nu_hChnEO4TYhD$dd}qdq<GXhNM7_h54??mqZoJ}0l!A+ew;z=^uWgm"
    "7{sp`#IG5|uNl0Hfw<~HT=k$;^~YA$FEOyR&ASd9S310m0H7jFnmht;W~m~=d{(RGr~}9Kk8Ghzn!*lq"
    "r9rmlEybhC`P&ZorVSsp!FO%&eH;AH20ymJU)tcOHW+`%uQD{x8W=5(`RvnfozrEB;?(BZnJ(8fG%fg2"
    "FQ}`6yq%Ijol~%=i#3S(M&)ncJkvCb;ddSQeGDIU%719XzdZjML7$#!Fdg`7yDWe>w!fK*799S*b-xbb"
    "3cQow_wxHeem~0ZFY^0Iet#titg1bALcuFr5DjzVLceYmUm{mu`a~NoM2P`Mn8vQ|<IYEej18LC@5!-Z"
    "<L(ze&bN=BIq~i&B>HB-akNUZx+kW_T>xvK_MS`hh3~X<n?zFF`g;zrMVCNPn3!*OZj7Eb-@k8LK(uN2"
    "+oS&jJ46-*a*KBg-Y1UzF7mgqh5SwSj{}*quN=zd4d*~EZ$t+&qYdg%iLhNAC=u;yhf1`!yhEkh+u@;7"
    "VXr(;BHBX_l?WT`ffBs&9?0Yk`9LOb)CV&C27Vwv-rEls@!S64BAz2ST*NaAhl_YV;y{s@#W-BVb03F`"
    "c*f*#5zn(6F2d~0{(NC`4rB`Zb10Yjq64|iFCEBaKI%Xw^H&ElBfjfUiNKT{D8bCyflOxN4rDTOcOX-k"
    "zWuo^Zty^n4y$;eRK!N^FR_omJW%p554!(>13c;rh1)#r3x(S}?hA!mJn)apwprvKm+i37FBERG*e?`r"
    "v*152++opQDBNb@UntyW@n0z176D!;+!hgDDBKnyUMSoVF<vU&mO)-9y(6Q%P=22n^YSBYN$1Dq_eerN"
    "e&CR_^ukm7MXDb^v{&kS`H?+>*^eJOEWQ2sxdSrZ3lHs)0$+ZjD=5DBL|2r2@qw<e`QigzarDIpx&rHq"
    "4|GM^7a!;fy)Qn{6^mbdpes24_<^oyeW3J@B<~j<IV7O(f9z!${=e|tj;#N~XM!r=K(T#Vg8fB*s7QGE"
    "ksV#b%a81+BVKr9pT^>aM|PDOKYn0W>+$3Ad-NhdeqfL0<i!WPZe@STmfGcTk)V<JK^d>DIb6moat;^q"
    "I-bKty!z*G5w96KT*NDl4j1wIq{BtLs_Af%t`=&4$-R2214UaptV3nG>a8D?YwNiV72H*g{ix)w?(9dU"
    "cXew&D!r?GYb)GD$+o|Wj{0qXp&jMifnsgN-N8Z~rQVOq#X7(J<#zRf`^)XB3lEfQs}g@uC{i=-FSTC>"
    "`NOhaOBv|~M;aYOkavS@J=7ca4}wX|rSraPR8H>4PSJ`cle~@j!>7J->RgLo44)p27#cTga+_2!c(vSC"
    "=qDjm5@DpWJCnKAQ4*@czGM$yfCH5?w*Y;6`|bU!*KNedHlp`-<`kwKUFpBe@N_ySXXJQ5jV|MATe_3Y"
    "ljnKfWN27aRL1-A>*D^+rp~{lIRUylsm#peXbpqP`lhyMT{Dl+T_23(e2R_H%vuikN2c&;?u^c&32{;^"
    "&_N7L1@b25><)T)PO$efrsk_fi9Y9cF>(sd*pl5@1z=JdwwNIln(vAkYmB;Le?%U>)(iH*!WeW%R~hfN"
    "PS9wh>eA<i=PCh{jhdU#_ABjcqB)EPV15d7|4+3dQ#tOrK&1cAH%sOGk@X7n?P-*AGlytw5Ei7qq8A<U"
    "3)k}Ya%yt1Mn-RJb!cDP2aFUOscNM&H<G*V{#^0OS;tM9x-yyO{yb_imm|A299S+#b{MWw0mE>R)2M2L"
    "rj(Dmg*MM?wP|5&3C|9jhX-~oxi;Nr+P-U~S3KP(8y>KGGPBz*$bR%GI3om6@!7dF%*eH#Kv)_b<q3#0"
    "*?B*V>{j})ESO~)*it*|SN{6Yx1*s?z8kU;C;7%?yG?Jw$!pmsj{I_V;~MN>vIjnS6GKbnVPH9$O^poE"
    "?_wCWg`Th3Zg9R56BQl~<N&BzXX-@{V1xevxg%Po=@LS^gpe*Fq)Q0t5<<F!kS-ylO9<%_Lb`;IE+PE1"
    "O9&!Ov3vHmFiK)e3-yg?w{xQ&<563I&dCqu4Q(dOVLKDO@ala}A?t^(;v={1`*V9WF(E%Faq&V8%ys>!"
    "fH*bpmM{+znqW^Rshg_(tv|=@S9Cw!Ji_lCkx`S^W<&QZx>*x)fW9wBRN-B;SFG%0kZ<1oO`F=L+}l^q"
    "IPf7j^P)JIwSV{}Z~w^uVarJF=2_XEFg|Z=>%%#|N4v;gk-hXB6!|aIJ}F-=@n5J0x_qF>R3CcyrJnp3"
    "y759EUhcr&*55nr%PDZTc&LC%F49kK6i{b^@YayVAQUdIqoYCx^uIR>wS{rcF>#$$g)XZv)(Y<kVI}+w"
    "a!a;aYrJ-&9~3O8D_xL2qkfNb3|fZ<Y)BHNs_EL=dbz7ALSDSppqQAF&JPIcNlqsw-cfQ>VgQt(s+Huh"
    "SWLlQJOUMGF)YDg1eVtjuf{YRi0fHtn+@wu#JoU!MKq;wEJIT{&E!R)T&Zz*nz_w#4cpSagnPKQxu^|k"
    "zp8bgxq+Y_Jr)%*;y9~B(jkF{m{s)&!HU~;jIPkCM6&U#x~Kv^tux7WlnKUYB|oS$u0<Uzf8FzA-wo~^"
    "b%>bMxn9~FW`$IXZqlh60t;s%of1g$e3zqU^GC@Z=(1UvY|)b~da^}Nw&=+gJ=vlsTl8d$o@~*REqby="
    "PqygE7CqUbCtLJni=J%JlP!9(MNhWq|Npf`7o);|KRa}6&M9iq$)b@gY_H_piZsDB9dC<=<{kzT$1&w{"
    "rC##^pV66kb8h1}R%w9UljMzzT$?Qlj9E-bKHiozl<aS7O^3l`OKKMIY8H*;jDRgUJ@(Snb*=?;2LgEX"
    "mh*`KzoCD2jWvwEer8*!Z8hi6#OKpX`ul~>8#4XO4%yCdnSH(e;_O;E26w50L$TA`Dm;2&S1)*+UztUr"
    "Gi-hY;)A?VI1JftV7*Yi^J)eoG9uLh{2cMmJN_ZZIbVo{7=Jm!BDY_^;K%*?7ANi3Pu$M;#Fb#;=*^W+"
    "O?~o667Szr;wyIdD^}}f!&+_r{bqS5erJm7p5nTvxb7*gdy4Cx;<~4}?kTQ&itC=@x_e6{HUmqSa?_<;"
    "oC{BMua%}ju$*%pq)*hb@tZcYUG%-XgW_)Veg?)-XT9tZR|qY4H0}rL7@<HIhII|1BF~;mn#7lJp+%f>"
    "Z8<?YQt_RGIjmcxrS5?ySLMm`22JJRi7)Jz+>+IokHo}x7?D|hB|^+v!{VqJBwyyPKD@S&?m(tHkm(L&"
    "x&xW+K&Cs8=?-MN1DWnXraO@74&=|f1Ig>bbKwknW}d-QkZXip^!a5S!H(!f5_DqY6C0n{_{7F1Ha@ZO"
    "iH%Qed}8Ah8=u(te=-{{>mljX6EmKe@x+WLW;`+Di5XAKcw)vAGoG07pU8}}eauJ|YQa8{U@4)>+`01-"
    "uvcuK$U0Zxi-+sR-H>spwOG&OQMs{3qi=qdtgpoKCze04{E6jHEPrD86U(1i{>1VpmOrulKau5!xtw_L"
    "#DgauJn`U(2TweB;=vOSo_O%YgC`#RC-UIpoAUzWasnHUzm65BUmhn)?mQq4p8oMF-b|dn{@j-4JFp=t"
    "pIXu4BU#!h`uf!u;LPwIv@hpg1XzlffG&}AiIfFrgpcpBSkR@~N8p`s4J~*}(0G&AVSG)rqLQ$YgpDL@"
    "Bw-^78%fwm!bTD{lCY74jU;URL}5dgD&Cp>SM+HVwJ~_*B_B@YjtrY1VE`lK>sQtFSwBMDlg~(ada`kD"
    "YKMB(EQC!WR&xV89g^<Trl1|KVzQ#^v8`d7nLA%{Q)sTX{RRVvl3y$Cvs493?7`$d@G3?lB*#k*kNk0|"
    "12ncS?Sm!aYIDOYed}bnclyN1)Q>fNqbIfL>!o@$wv1|Np<M_j?g;kFppPUE-jrtJLHZ0rU!1@uq&<p^"
    "2>d<n=O-nQ4N6I5#@k|5*r!4sIHv2>R2Mt;BB{@mv$Cm{$HW{r<&c&z`%33hR9`b+9g}0eTBM*Yx^5Rr"
    "$f-Y0VamEDq>J21u1s=ek}H#3ndHhOS0=eK$(2d2OmgMVkSlRhp>_tTjZ=;vk28^7RHX+_F<^p+#M!Ec"
    "FHKc@fTj>b$1?PichA0#+5a!Tlw{gd^6#!g401g*9IL=1$@^^+IS~eK1QswlKF>Xpg(U&+T_g<u8j4!a"
    "IHH+8N$nkIV98n-4`BxcAdkrl-G}MFa&B@x;#)6&QroKcAVjc(@9PKlG9G0#wdGhE%(0S8RLp@kotG5x"
    "fq^kQwGIK|`z4182pH<zZJAT}3nWiD5FQETL<kNKFj6J2Il>KK<31G!^d8}u1Bb&nGohMG{ZO|n0cb`2"
    "B?z`6>KYCpe#y#Z{N7kto%&JxCSH>h=vG}fcGE$Wiu|RAL(=OeN5|Lf|9MbV6xoJY^Ae|EQTwqJ&RcB^"
    "#w-2qR0W7URp^GD8s|ax0L{iL^b9TtJV(XQIVDOgGFphIFsO3@&{r}ats*2r$2Mwy04Ev)#N!SmaX+Z}"
    "=$BbSx)F?<Y6N4lm;KdLwR~NNyg+yPF^)sO1jwv(5J+e@k#l7a%RKWiJOp%T;YQ{b^&L@D@7%&8z?NCu"
    ";ZnD!D$$R=E!j(c1nnu{c0xh5CNAOpk|(G&CkfMru2d#*HVACbJ3__tju38wp<ixFPj$|`F-Q5xDDVkS"
    "W?Fi^yuM+j6@k8i1j)Ek`u9eO&u;>Wsyo2F^`hc+FJS;Xv%15qzlv$<t1f{R+UyrG0^<f9|Kofn_xJ%d"
    "Z5{&3eFUa_6m9BNOj8kPYMc&Nx`?S7@_cjQI$V@4&uQ=n9spaWHi6$j;>+LJ&yc-%H&^y%x(0VL!`Js2"
    "@cL$5z-%pIEKZ}{*9Yv*%R|=At1)ZOi}#>tHtxPQLhrmc%G-JIHHRkIeGM=bo&JW^>QS%`cAMgnI}PzU"
    "JI#QcZX;;SX@*lMq7r41s-5dWTw%I|HV-h82L*z74s#d*nR)_6j3z*yPLZ;?i}Y;;q_e1rcT3#u{c7`U"
    "Q^X4q*W_0u>>?KhhV3ARC06jZ3-w4MY2!d*n3GV8qEFC=|3q#qu}FzUN-R=hkrIoPSfs=vB^K$w!y=&~"
    "uJs@uZmViJv^D&HDIqNx5kWDj3^`*P<5{EA!fbGIF7<pBWAD^sRO&vMN{3cccwGScs?zcl!!B$hK_io8"
    "xz8ITpOiaj+RUc&(roI0!0_QM6nxZ(XQWe5<QGx%>OymU)_UV<7iI`>&(LIphS|;@!afyrD4Fr!$pdZq"
    "4v;aU^c@Gb!&OD66r$;qG)_2|1U^#Dng2rgnzY`Sk}Ael6vaUP9x=k2tH{ApnFpf^9gZt?kW_r_^mGz_"
    "kbXm#1iW-n>IjlYZ*k&cTKb2{Yp3V)8&8XIruiVB0B6{|S%+wA?M$pK#`rJjpF*DB6q(~^F^!Dn6Dy(-"
    "9KgJq>H=x`BRkYV?A_Al8mlLx6yyUl_@t*=aiH%1^r)dx*olE%uhF>=g<9<7otgT)nML@qJ--=UQpLJf"
    "7X=yqhpEF&ce|&9kpU*FmdZ9|Fc~_p*SW*Fy*7f~D<c%MKTC~=2OcR_B{2qQg$M8HyUte?J1WX7LG)Z^"
    "dqw6^mEbtve~<q~y>*h5{@?b#tvPNRS@^&B*>x&*oNV&o2Wcc(IxCG7&B)$l%cY`bAc-puIfvv}(r$hK"
    "{p%~x069{!>ueGSuCfN`20;*)MmNxxEGcD4DN9OOQp%E2mXxxj^q(9iTb=}X8T;AD%!KSE3QBal9|1wI"
    "DtOCIpxY4rNF5uFqH2Nf+J-rQ3p|o=%N91};L{caeK;(4UM_Faf)u_wA9g>@!U?4#Sp#_z5ql`DV$@L$"
    "+561#WsWa%e3|3R9AD=6GROCO<@jiQX8nPDDwcVq%p+wUDf38~N6I`>=8>}gz*G7I>T8Z24Ja?Pw^^-l"
    ">6=ZBX5_q)Ln6BmnUB(1nYNL~2D<H5y@c5v*=O-pK28$^$knxf*3~yaK8<HM+R6otz6II^S{>dv4|-p;"
    "C2=YY2vuRDd?W0E7ejVkf6vB!p+$^24L}^KeLP}>$Buc+ATJ5b(b$)D`R+J#$(c*eTyo};GnbsX<jf`i"
    "@wjBq9OI&xl<lI@MYZP^B{Q0oE4zgxkDGhf?o{jB!UE2lRZ;8W`o9hPM(`^Q+jkAkTMF=Ey^iZ30N3Fe"
    "EOp@p%#|=BJ4>R%$P*zU*r}Iiz_i_<6O|eIV<`HDcskfEs?E~r{z}hu;&;L8FuHbC*7$@Vo~)4^I22bv"
    "x|X4~&3cUv4`?7dadzdsWI6JgRa}u5q6(cRXcm_br<livBs`1$8<cH6DQY032q9ih61WLz5`Hik<E^89"
    "rYvnzySOVA?c-_d(Y`<Z{LN>^nH$dBaOQ?HH=McQ%nfI5ICI1K%=oD@W5ao6)zZw<X4TTn0%sODv%r}J"
    "&Ma_dfxkS}Qu39WqqSwP`q`^~_Nt$~>SwR|*{go`s-L~;XRrF%tNwq_tA1P59j;m8!8KD@hg9<iIo6y%"
    "zy#8hzXuAL#o!rIc~0E|ai<j3RbdHw&wD(ZBqa!p3rA0SX20MQSL&FRTb5j{oM-am>A+;MA&U)JY{+6m"
    "78|nIki~{9He|6Oiw#+9`0t4g^m&;H&rEn`!ZQ<|nefbnXC^!|;h71~On7F(|BFmGJ%kMS4s>?c2X`3z"
    "4{DcKcStv4TSbMTSthUcNmX>D`+ItQ-O(!aZ8D{l%||j`1v-Ho)Vt$2|NdRbpBEkUnk~VQkbl3a?uuIT"
    "sEuBB<yA=veJECJ`UY3e!hl(aaHegAJ$gwA*lb{x{FAzn;_gbCKgKO>&zWJ#qD&TLvM7^9nJmg=Q6`Hr"
    "S(M45OcrIbDDz(uWsoE9X~zZz{0B@3M~CFQLZICx$hr!HzIofV87vsFxtcbEqQSP+mm?X#yypX&V;Zl5"
    "%*vCf0~1r?7-EtKA5(|TN=dQUAYyXLwn~^pyB+f+W+@IJWhAtqWYusH(@^FkGm*&Fs63~6;V;Si3G<ec"
    ")Y0^0*FW)*%N^BAWX)q|g+Nz7Idata^2M&JV8A(jTKmNN(%rA2-`H7U3Cpj%xp6I92UiBtky+)V?)S{b"
    "Z`wepmt?l=879i(^U)L2CaIDQ#9(ukXFkeau?Ic4aIg!v<${b$m#aMx*od-Y60v0ScaF4b97<|yOTn$n"
    "zxmXUobt9`K7De+x#?yl&Uh$$cKg`j1PhfIh*YLVXqtqoD3W319TV6Ql7w1f<S{Et*c+tcSl`r53k18n"
    "BiWpG5?vJgbqCA<$;lOOd_3Aay*JwqAa)%Tf#y78xKi(2lQ%2Z%B=8t>dGjHrFG}Sz+i&Jd8{Mk&YSx#"
    "szBd~E3>@Wz#_3Gg8L6WcG%LwPBv9vTEMiiIkt!o5PaEfLFXoaM^1t0{CQFG{F`m+JEw)j0J}j0y+dzq"
    "Plk-dgz%nEyWdiC@1-1!8-uVaZ(AxheB@yY^E{L!s#6|#9Fb*5K&Les;}SFQ@ug9s<PEvLnTbNCm;o9H"
    "QUmFN7<gmyxbkfFVO`Wq1DH0PQg2=~196<GJ1;3K{l*zjW<fZ`^B&;rpt>$l+q{y)O4hz2i_l+v<D<9a"
    "ZSRk??U7Rhaus|HL_s?b2==@Y+Wt|+V(q`(qF?a&8dJeDJmr;8&FbUh00b2*P#0_A`e7O7T{hWeS+LW7"
    "Wy(yaZVx;-c^A&R@b7gO#_JS!uS1G5ogRyo9g_;bEzDfeE^hhkj-rOUYDr!e@B@#Ju{-9+`#ZBaHhlkJ"
    "=i(Ss2Nys6MC<SHd}p?g-F`GbJiVBY)|+?#r*?ntD4;g5oN`Z%_7t5K5V;{+Av!bI*(~9cA+_JO;!Csu"
    "{)lt%{Hdm3qm>k1mS~!s7_=M7(*`Mo9_ytOK0G0&-07yLEPhH;`MbhSZzd5)g{z`nX=VZ>r180T=q*Lk"
    "CmZNB%}krVyp|g@g`LCN@0;2`Fl*{T84X-7+4tqrH9ph8445>l)uxV~if9)e{5YjBN6RXtac^ojYhXnP"
    "L@nqWJR{U1vrV_=?Lg_$d)#as8--CwgsXC4VR)mqD6d=<1CeGIZ31g<ini=;S8)xrUT8R=rUo5r*s<sF"
    "*mHI1mO8}j?P@p;V5v2mcHuNXb1f~ivO~&E(73PYg-Vap?s#ij7W|k2`&<^pdG3}soOw&%+xL~zJien?"
    "tt)@aP9B)(1?5fcmM{`L)Jc{`Ufw%_iPh4Im=tTg74Z8wXJ>s`Rpb(fCM5%DwnTY%e_i5=pho##<;wk%"
    "V(UCP#*}`t9Sd_A{T2fc?Uo0wz?yxjZJm6KXV%0upSz-CX8o8>wEu5Y!VdkG?{e-Ain0p1<EHC1J$Ea3"
    "Wzjw=5KmX7k^U8Yw5^qMMND|1HQcL}Amj-h6HL>UD}0S_4Bn?|=EH5-yWOI~BV+ClguYFEmmzgKD7eT$"
    "ORlmOvXVP>ajfOHE>(VKu{28)8*Ts}^%y^XQk$zKLtf@J10Yo|uO1^n+b2a}?njV|y7&a6gGcoiSS2rG"
    "h<TFc?+Frg;07Om@q(r&k2-v|DtYAPI_%$H^14SIH}`mUUoRf{lUrA;@I_Yzj;xSdxoe^asWGABcQ@DQ"
    ";cQ7@6gepmuTlVzfYWQu$imVrkCM%q2d9mu;B8eE$_ZI84T)#bS+VKNw85`=hNMwd=Ro_~l-h2itgum@"
    "UXu^=@s59@J^Y?0T4d+-L0O|8x@Z<YJGa9NIUl`o+id??bDMf=hK$QT4D*6Efa3-PI^?};AgrY_@A?7S"
    "J<>?*#7$Mn)uZ@IqB+JgkMiZ-K_rQk1bVAGb_Kn@q~i3kZF7T14Y2$@3`9(M1W6Mzh`L|th+gjOzB~W="
    "^;^HzE_cq~?T!F0&sw)aer#QpOiT^>yKlbzW_y7jFW$d-^JWOy{=~Ama(hgr1q7{p{U**wjfDI+-+Yq*"
    "zD)o-=_5N&d>5jjhVQl(;H~n!xHqt)lgX<%`#R2k9cS$)2~9AN|6M!V2h;bjUPsy2_FXUxQ4giV2>G~&"
    "5D@jy#gFfQwAs$JCi~;7Z*A^7n}Okc{nc3td7VO{N$?}Q&SvG~re>PbLQ5n8mX|sb2vjA8){TZDn-q&%"
    "&l0g{G-+tr<DDiVas5EyA#~bs>Z6=~bh43SPXxfnpo>G*@Qo)fe9Ec*ThN|SuxP%;h*(oCfDVf;94#U^"
    ")fh9dL0R0?x~L>U4vSANE_hOap!vYCw*osw*LFsG&A<jPN^~>=XjoDhow%$32c^mFL|R&bgVM7|@yA0("
    "%AvMeTn^R0M$2t&n?JRUDiYwJbgFq^V8gQNnIkT((Cy_<+w!KYN&jX1QBz=0i=1Fa4+?Bh_NVtnwTX)|"
    "$dpXhhcZ~0W_{Z((I>+>UzMnW%SQzBh7SY{DgoiWNLl*_j%thDYh1@ZKZ_e!+%k1hvB;l5U@>U%)E)sM"
    "jE^8Xp2G5AjEbG7_~$y34`z$Tw?aVb^@JcN&8H}@2brAXDP#&v-3=*!{RCXZ;;!3uAh|5PVi3=|dfB~m"
    "&C2zyEZEMXqKTZ~x7OLCHZ<Ny&<AKg@(HgmK)6E?9V%vK5CLSe^QXpmYAGRiKFR?u5amL(y{B|ONs1`}"
    "N9Wz72Z@=$66G_p?Pp{n0Pz9Y6}kpp^r#ia{k02K_&2!g0=7}uT2*z9F0JYw7EkM7&k~KSa|c|rWaWx6"
    "D)G@vUB@WH!361>MN{$d_~X%;2S9VrKD~*v-<qt*FQb)x<g+{6$9=e_HJ(7xX*mdgFzw`eaO&<g)%2nr"
    "t@?bD{Lq%Yx-F&Xo11!}N?lhXxKZFED5gP&NO({_f-+P0NnDvj=Cq!5eDuhdD%9mcmgT-Ws$oqi=MS`|"
    "c49toje?0H_KF^3MB%n@T(md-fy1Wj;gb$X%uvZImUrQETUwh6K&`vSolSoW3tCSC9iOX2MM7gpeQ+Bx"
    "X=#E*{jO%yN7%H%1k_;-GUBS~9e!W@cJ4(!2uNVup-}sdN@sC_fxJ)9q=hhKNVB@z;?D8$lELUTa|9xm"
    "9Qi*SB*pmir*O24A|F~g@M{OdB2(SY5;_Lbv$N61{It^0Wq*J1SLfC{73>KDLV5Cj&w*s`0mLdV3Jj#y"
    "tnu_>h?)152c8u`kNQpYB9fFHyoC=j@J=nk<L<H*i8AZywH&yFJ%CI3(*TMs=C9FU8br5hG{wU4v(C9t"
    "1Sb!C;oWAf5WMJewJCB@FXDQ9BUGxME&8<(OKA2Yq%W2xZO4wDq@8K6?)d%DIf*|pU007!oT8?OsL_(~"
    "(|~nS%`C-9UZFO>In;tJ1ZJ`xyn0}?azDNdCQo>40sru4iu==Kx^sfpc_+AiO=mbI=I2<=`Fre?zv%@Z"
    "^tbK+C}lM@yrh#`WF^rI?MV|KAK;NgkU8=UJB{GpznL_vb<xio+%GKrg!Gg>9R2X)Ew{d!PB<#)tl9!U"
    "k}C9~EGpk#+L>5~L#pD`w|G$3HpLQGg_;mZ!+l!H(Q%FMilh3PuA(&UCx9i|(J0F_k^!N5y1vs}>VLi9"
    "l;@V&j&HWP+G|$G>&hd2zoumjEL$(*fDEi3-HK=!a*aMpLc2oRCD{|yWsvl_L(hH7Fs12}dHRq8zl8X_"
    "11@CE#M!U)X~Rhz&QsWR+60fJGXZ^QS`d*f%)H!lE+!i;C;ZOyZ||wY4b!<c*@UPA(nYy_Yx-F`&%e6?"
    "m~QZt^OqCLF-rKGvR63Z!pd-$o)mR)!_zK;TLV!6_*>K%AUzyC_EtWWJC&~~@s2itD4eE4DKS9anSqdq"
    "6*dp@RD?g<L|JJ^07W0m6luTiS@!}qk^Krpb8c=pEso(*B{o*!e8E}+hv_tL-!p-osiafn^Wy%19Dn|u"
    "Y-!1&XoZnUNo*gC1~EZoPXo{TjHmBKZOJ8MJx@WAH<0B(d4)1`+AweEhXCiBTEe^>b*u{LU*O}M!V5@s"
    "a35(&P5bY`a#`Xt&be1#fB#03-+lG^)hm<!#v;BY`pxVQj?itxRh_L#{jGdBZa$ptOfg-NeMsox_hs8}"
    "#9-pOjQWOHS-E#D!n~Z2QO%733hR#1Rft1~P@YYRpvZ}A$IPMUFg#a`8HWPvGKTmlthn~HNQ3-M(8>K;"
    "zC$6n)r^2NJ#93F)T#T1bA#^kT1J$J_%7aOUJjWsMQmlr+DZ*;?E8r4G6W<DV^4}hLB5tsk+M`3nvp-d"
    "%gF9)Z!QBAey(9l?~}ssU@j)0bgvPxCn118!}!7&$t)>z?vNFKN@BzaW(!~s&)t&jD+8Rx9q#T#zMLTq"
    "ZR%J?iqvW>hw6r`E41PW^&C(EHIg4m4it{nK!isglV=GZaZmphF?UpuO?LIIaxBX}<|^@d3DgUfG6V@%"
    "pS&6P8rU))bx^y6&yd-XK$F7*fzpSie2SSAzaw5jmpwYe=s_5`+K9eHG86Cs%i~{?YYE=wiAJDuCrazK"
    "$bbr1B;5+(#jV)y4{$TQSQ)_uezjh-kEmZ2qj8hoRxcs9RZLvWd)HoB=w1W8&Qkfs8t<!-362Zg(>*qq"
    "v6y`zE<p77F}+D<+tJRJJ7|zH`dQ~u$bcQr=Vz~las~wM83U-6{!nxvAf%;JsO&tWwIH1B#s}an)tr@U"
    "+#6xiZmBO6*ir+lEuG!AMLf+A$1EI%0<;+NSF%~f{ZFdOrV!uJ6qT&qV^`nw(HzxoXGw7kgJ*Im?esB{"
    "<rCa|Eqq4Mqwb(>Ry2zv<a+ry7)yZ<Mh)SQ_2RZ|>Soi8EFiId#UJPjq$uf<V&N47L+WKL=k$0R=`VWh"
    "P%P&Z3l;tq$rgvc>Qt#6dU3Dp)_Rdg$gp*C2d7Z%B?H4n=(GFt;>Kr=u20bL!sf+Az^sH#(ZJC>J}!%a"
    ">9lkJHcY-efQhil_DOq4xW2*LR)&0J^%C2q>Qsj&VU3I}F@j~&3io<g-rV{;9VeO`M|$;ukLesFD<Y~k"
    "fs;-gl91xs4Nx;+jCryTQ20ea)~I6=B%Wc><(q3|FQiat1sh`sJG-p}>+5u6ZDr0#kVPk1%yY%H$Yw|q"
    "VFT98(K?dcP(h$(4bh-bv&WYMj!bm^>R|cYG^Eu^NWA~q>qrr7L5xxXs{~gkz_`4&0lFLQvjIZF<rREA"
    "rauz%5Kd!!2BtVifm^LxX4_u89ANiX>;CbeEpAqF-I*3Rb~nWW_=(!xG<~VUY+8z^<fL5RatuTt({sEa"
    "_OBRcZL5zOe1=DNDEw@xiwfZ-6pN2r3e3@pN<3b5RdO$7?w$7fs(b(H@+*@(ZPjpJAg@g_AZNr$YgN*X"
    "?@4b36QtZT$A{t^y=tDmi2<)dDn-2xsTB2fNCi~j=j0AeCjA5r1WB8mr25%Lf>PoMCKAfk3ix$4w4soJ"
    "z=CpakD0p--E1I?;%~y*Y;}Evvs^l;0wN)gp0+nd9pc8?Yyr%C*-JT?CuLD_1Wol)af;V~pOA=BA^#a5"
    "Pn9<tJ<CBk@1fU^orY-}PEocL&?Fn>Z7IXSP_|&r!JTj3UU_|uw7IHQMSWJF3SLip(eQSF^dIbnl07Bv"
    "fMkZp&2h2bH_{mTG&8?MpO3n3g9f;vM^DObRd5_zGYNJpV0KY~mZjBz*ne1;Z3+aQ@<-QGWS1Cm?*2h1"
    "iYfF{bC&{%lSJik7I_jRjaN8<F{lfej2mgE9;ujblJ1-oc7}T}%JCR{nlvCIFvp%w;AfjwylmN<89E-0"
    "YM(aH`J(iWGkejk)0;ztofH*bvAd;li4%jp_b`M{8wKdi0YVi9Vs?$qp8MX2u+YAvW#~YQ3qy)f7zb>Q"
    "0VI8ouzCBa6a}*&#PS4V7khYL$eh#u!@@as^fq(VHCrsieKiU{LQNDh1yo8z^VW>(1*x^o#q5L8VIz$2"
    "C{>M3G*jxGlQ+a|Giah+Pn98-<dIAQ(*pilD_*Ht1>?W2f`Lnw2PznL^)hsbQ}<7jW`xjrQz|QSWMz)5"
    "%<(5u=Ag;p?eDvaecXxlG?H=>Wh8%5J3Yz^M%CeEncioWyG*4smCjW9*HF0&MKYbubT-r3OlLEl{p@s>"
    "tV+~o2+!Ne($Y2T^tmqkrsbPMx=RT_asME+as+`Ax*YTOBWUY|B3>p(Fqy8e%LTIK+Auo39#OBIS=)2`"
    "6lnRRY!?+DeWRI}*EJ)s=)&S$(PUFS-bi3<nl62TZmlFQ?+Kd{zQ9|OvP!Pz?A_2!>&W&>QYU4-=|=!F"
    "2Lrp@3ja{zjpeHB@B+pSN^L_Y@Q*J|BYk&x$m_iqw!qhW=BPD%seU~6+^^WT^2D$D1~a8n%@XgEo;>i="
    "x?Vduk5&hbFk3fmLHCy@#ZB!nhDp)-J2dsrXo`84ja1iIL&6f<vMA!+<>_@0+>(%639`FnABO`tdxGBr"
    "u4gdtRRx^HXo07&`i*`-e#HUx?HC==oqv|A4VmNZSMF2cNw_{Vd+f-P{O>Q`9iL8jW@r)d?rbIwq+l~N"
    "BNn~svksZQfIZ{=I$bqgx#EkSbLxg&SzX|lD`cDWYzHPnRd`Q`y7jdn80h_uwW=h<URhKP?TMV4=utCS"
    "HWOj+_hMg|e@*lKfonq{3wX%ct#j;;2SY)yI}$WTNAHLjb!T1DUdKRooQh6k6@=+?jq^bLZ@fw};I_HP"
    "QZtUcK(Kj(@o;?8&eabC&ar|mos)N&*F;__KZj#KYMtvh>p$@n`7HgImswtB&rFZ~`UYLUqSai;YS=Bj"
    "BgWxB`|IVPV;I)xX+G!IkEHgZc?=@P@;&BA({`6*lLWvS?8dEj5<vHw#RfI2M5~2Bn|0+LB!e-yd=xN+"
    "ZMXv^%NiS}*HL3l6di?-XG$Cq^DeCBq-bx-x-$?8$YJux5SXlKK7CG9-x@7QP4W11InV6E0OFg_QaB!4"
    "Ekj7ZxL6602q$~AwvhO9en=WjhOiscEq<N_=^vqb2ocJ6F{(RZ*G};q;d$8kmxh@~-p$>8rt$yzB9^Yq"
    "&OOGRkz04pN@@{?TKL5Rt+EV6J-^?OV^4hir>0qX$Dl;B5JKL}`=eSbDuKH52ZV89E6hM9>1?2CB%a=*"
    "_-2K#AOhz-ZBY(2E?y|=xT$Yu9NUTkqHMt#ihxDvk5RNRa>j@!nF}B(Zw+<$A5-Xmd<hbJT42!2ersVZ"
    "KyPCD=}%@jzMAB56t5-ykvB3XqU3?F?P!OigeY-`yc8#Lfg|?STTiq8M-xZO|JgxR(4ALXkgo{2?a^2C"
    "?CUL9)E3?OdJFPvLhe66H*70GNG$edO9?WYfAdrwZ$ces)u!843UO3uwkoP>TPZ?fv2V7N_=b>AwdWh("
    "o^Q95Kts`;zidJN1(DxvL4JqG@3$boCl3Q%xw8e2C@HeLy~wT<nQSjIks^EBi|k2}{q052{liYXxZT!V"
    "L`jj|?L~H_$Ygtwi4@t}USv;->~AlE&E4IyNOp0J>~2|KyRQhj?NM4^yIa=RF0QZLE$eF+*Vpcrg|mwb"
    "XLrji-u;G<Pt4+7KZ|#_%;H^gW3gox@8T@p-7<@JaTf1xnZ>&}iznY~83;hoDe-Fc>Z@%<80qcRwv-|q"
    "ZVSg->H&lguY$(+i=tg_DH)X^r@NnA1!BRrF%NiK_|-FoU)jR1pDFy>7Jl<g;Wwu6_fMDo-W1(^rrup!"
    "@3yHJ@V4-`&lLXF6rMcO%M;tnlV^H)VtaY=OfOGtFHgRHrtsIc@H1UEv0XQLrt2oQ>n6{1-6ZO|Z=b9B"
    "+o<lpJX88Fw(xDUd9F*aNb<;==O3|svv>S-`MqOP_^AF=_U`EixQu<MFDmq+|MXK_$UOGf;%@WI^r0fj"
    "BVRxNi0!eHrbgfLPd_Au%wu>ZiY75nKc}VagYDv(1%xG%2flj#iLc^EUO)T9>-d4MpMBu#_<=XiKJX@f"
    ";G1V3_$Gef+h-s6Hh$nQ&pz;%_<`@9ec-$Jf$yJvz>@bLpIwYU%36GIiw(*%TS_b17Nr0HTX)n!F%m!P"
    "gQi-(b08;eS&dPV^bs^QtbWFGR4zPxF?;fviy7Oem(7-9h(alQwI&OxS6@AB+vuYr$s=Ds|H#+LBX6F6"
    "<c)pg_45sToiyy5=O6hde&jC?-#`5T6fniVd)P)iYzgzg_s_QI`?x`nef{hMNNoPM?6z_Lgpwk!wikJ&"
    "MV_eUmDclmdl_xb*V~JHEk)jJFY-o;e6zjCH&W!=?M1$oB7fOl<S$a>yX{53lOo@5FY>)P`atk_Nm~LR"
    "aLXIlZYfGQDzud@C@G-dCxoSdr^0=|{iS^`FU7=@Rr&(H`1aF{fcJ%;IOQ+}$o0K;DQD!&UA&!b>1f1="
    "Q?l)Hk&%dSkN@_sTZ$2m3w`~1dm+I2Lc8V7Q{@0nc2`B)Z=uVKQ`=v>L>VvV(PTIXeY54Xf^k}C_lZKg"
    "5^laJw{)8zL$N2Oi7oNPT}hhj9x<yU&o^C%^ViGw{z6E(63ZU5^9lAx=?juhFghs{N9&aLXR%B}>`l{g"
    "b5D!b*LG4o&=_celXAHv*LbMvd`hRyw7PtqbJXNurIq!Xt^LlH*YCx3C=HS3E?-@~dGRs^d>aFHUR`~T"
    "dr>)d*Q0cF$q`?0F+PIL7Oiu&0fl-(7^y2ZQGY36p<cZ7VQ4V?8!5=tWzQ-_3)j-oeVBga0btpX^S+v-"
    "mXoroN-|8xR>9OE%EK{-NqOdn6}i~>;eTi0iZ%+RfpK*;FD_u=3tT9Jf%Doc=qbFr73WC?Ne(_(X~#t5"
    "z<2-ej6528^(9r7+W!>vp5M6|IElqbv?v^wpu#PFExfw)W8D`IUPT%z_L@)UM?s;Poz6-t{!R{KIb&4E"
    "7(fk%zEahqi<VWi@$!%j{JqOosOW!-PX!Ejxu$DhB&Vw?q?TnX8K?z4<kmN#{`I;NRr&wwc)<E2%kI;A"
    "=<n{fq_{|v^*ZEVny(5_Z8!QdX=;jHj5krMb!qgpu+?2~H{_iG85cyqJoFO0^bgfT6yJ~BWGrDLL-hoV"
    "7$w(@K<yUJ_7RoV&qu$TnAhn=nHK^yZV5!?msa}2iULQYkqPN)Yb)x-=Bkh>E1B)X6t(Dj>co}7e>!fe"
    "_rdBQoW^gP02RDx+DGGf!-H6*-g`KDp~GQ4Wt;EUH*lE7BD_+`-lkk|2nI^ghejjx8;lM%gaU!F6_9+N"
    "X@?2Of<e?ZFv!0XqXnbCB#~5XM3j#j1j$B9;w?$yh$LZVcIv*wV>~pR7$ARXh^3UF+7?-90Dn5@(bkwn"
    "KO^kWFuacUZsmjZgs5+LM?(n=3hy%-8{S727p#dH&wm9DDMp3q@q3t}8n!FX$~-H1Mv&y>mU&|Qz9+_+"
    "Ybg#E`Z_Gx3Eu$-YzMoiKmsUIXV8OUr<7D=up_+;^n;>4xaE(-LchsGBqb>{AAwH<`PR#4`wtYGff`im"
    "B&t&w8d;$#sS}zPlz9a(DbR#=r>}}GP)6wEooansU`KOsuz)xz*FZ&0;iJyG5!9F5*WJ5gPi0?<dK34e"
    "((4GuMc;<80{%<n*lUtG5yqB>G)M%U-52W^AX|k-XeA80*&5Wq;L#_h4X3CvFp0e71|G7UH%%{%ZoJyt"
    "KS|+j-UKA^kT``Y2%U``(Zjb|E8AbjZQ_9v`Kq75fYB4D*Vi3M;p8kH)%i>*?QEb)MI|r^NdN9Q&cA;b"
    "^5?LGTx&}(B;?<3s=K1r{6`*oS!U4y2RMJu4}A<F9m6QVf;tN|;FlCNV5XmWSOOud)uXMr1Uo5fpXPp0"
    "6De9o(lvP@{Wc5f7p#RmzklKUp1lLnyIg1l#wpEf)Cq4nn1|ct(=`GRQ_Tixbg~8@eNgi!=y$IyDwA)^"
    "2hCyi#7J0xun-CgK`SY1qBoLWv4Cfrs~*01w?e~j|12z`v(~NKW+A>XJnPkAk5OpKDH~4Ufy8q6(FcyC"
    "<q|#yv*uec%L~i^2XDiweYk7vRu4eS!*Xr1w!;M^A8sH#6D$Ds2$S^;g@?(Q>dW#_{^5sm@3Agc<wEH="
    "?LlSN^w5`&$L^C8*DeZr_3Z;`%WD30oP85#zl*b^-Hu&dqJwGjobdM-$7Ssb_HF_lEJseYyTpPYfGB$n"
    "`>I&2=gt1|hOaS@RHNC-+R?RzB;>37@L1dCV8>rIk#B#sjI}W65HjU|H3ob=28`UfOQ<Ce`pBMM&I-KF"
    "tb;Fii6<anD8$1N0JyT^JnZx<&3|N52{h?dD+9=4m!bm@F{HpO9(&t-CuzEy(99fWD_Th$6m<fzk1MRR"
    "M}fPKy-qbucCT&bYnyo^8P-JA7;MlBy`+z7O_2eFx6SUzO{#g3g2Dp|2@fXoArq}Hf@tMo{33?YRFy~b"
    "4?mi-62n=cO>7>}FK9r8Gt6W92Om>^a1%UKb-tMP2D8<{aT7UFWT1Lv5@(D4QJpPcm;@2^V4nDYWMUQ+"
    "5ZIEw3wj9Iw0_*Q{y)20`1$%NG&JlGl%MY+hf;X8hK;B&Dj_P<Vc2W3Ugv8zy;chZYX*X!_^q8bgQCW-"
    "oR*{IZd)J{xOt=378EDCs^o&?&cx)HZ7|XWJB=*sk}f>?NR&gv4BkXx)G6E+MUk5=Zr!TrM5C&?M_nj%"
    "NqX*XO6(3%Yuw!c?K`Tav^uP%o>m_lSTQNgsdfQ-$Mm6PpwV~{%dHUaBQ~T9MiiMgKFX{OSxTRBTC)du"
    "p&RPp)%1n5`EjReaip<9;_`#x6q}ko)A}%OQkHKrmOlI*6y>MHPcL?Ej}v^Um0|5(r!Vbb)%?nx{3~^`"
    "?vJ^1Mmk3e{F-FMHX_gTUv)4)|CT@-;LO!s)5_Mjz;MxR!#d<RoD7K6Mkmecirj3H!<kPK*1ThF{hbHb"
    "8Q(58)DPY5#U8T`fN@#IAgstjkZCloi|O3@6bmMAqS=HhDZJHF^sv)wVHSY9Bh7BnM(#SOj=vinYUB5@"
    "2V~$paQJAz?#eZK!l6)7;vjVgJ{%*HBHx5egt%X(ycafhTVb*G3JQ#REZNznt|=`1eOU=8@mOlB=ho2>"
    "{K`F=j_}LhM<<(S{=9vGy7hG1|L6PkcaLq;k-p!b@Z%3Rt8xj1_0K!=kIpfCL%I4>cfxVG{4;<2pL!c)"
    "SM`Py`;&dYd7WXk5=Vpw#lr1zXjDvItVNNS5~MGDA!@`@3Q`0~I4@J}pLfQ^kN!D(;7`BhsM*1vw+H^b"
    "Up_C^hSWkXL|1|429o*m1zrjK?Q*xF<Nv>1PTdXto;BD4ydC&akv|IZM?wCC{}uU@Ab%pHw&71a0A=-O"
    "<#^;M3UBhxG_psW-7PlDbB*8y=~u75dHof+1jUR=ejn1W-}vO$--Yy>?|kx`zkKV{-*ZybClT^iRVR1L"
    "o(?lH{fz|9`&NGcBER2-XY~>PJe^0LHSoP`?@aeyoTo4WAmsn#+9p7-gG{b()*KiO9ZP$#yiEZgU%rS|"
    ">`qnrJlk%p$%#ArSmx{4<{qsLS`MOkShUOg0x#(qgy*NW2p(fz_i+hngDLj*cM(Fd6{~{%Pp+06nhmsf"
    "J~M56@^rcM>Dd}MNuSd$raXPwSy?xmo(;|UV&4_*yurA10^}i|6fLZub`Kc%MIT{ij!q9BBjDV%tCCL0"
    "EoR#Iqy)xWQVj%rOVIy=h1VzVKZg!Js+YLBn$|-(NLkT74y&?Qy2S=As80%v!l_HbLiIK*yR9qkU_vZQ"
    "A64+JcVCi5YD9xVXt6J4&+lncn4ps(-Xsl)f94GPuj@?YL+r_rj$<??(HUiwN5Ufx;wjQJ3r<B~VJdAn"
    "t=&$&JS?hfgp!jRC#m^;BPor=B+tF|r0@UOGmHElHw!Q1kl_(J+c|IUy;%`?H9u#QpXp|WZd1_jfm@W="
    "1%c9_vl<U(7d<}9O3(@LsP4ahJ%oMxMwV5vLd6DM*1IreNk8MLraz}jU`XYsP#tR~MwF+hP!z+<XMF<q"
    "6XnAGui9(NPb~ZHU9CE;XOG;vkvo<v4*PL3gTnrT=j74mPTOKpsROPX*p_}kH>dEINy_X|>QK53FJiTJ"
    "e6`sucaKkZX_x31w|+{HyAd?7t$x@z>IEb=Xtz~fi(8kDHcJf9sYP%gk80Qm`=e#j%^YH+(|DPr&)98{"
    "B_JhvyxdxzRY09?n`+4g)p!8LK0&l@4Rm^mujRlQ)By4K#>#at$?kYRr=?x^jpCv%7Y%#<KU!iq*XuG^"
    "chTN27i~0hlqPMP@ZG^1)oFigJVebLtPagYamiG7gM5hj!3GYcch<EScU|Ocj9fKY2x~-H$Onw87yvrM"
    "gjyvYi9(dwp(7$+hbJVV=SGQ%zKVJcU!^f|gPsZ-ObU(n_lQ!9uYl(d@j);L#qVd}3Yh`h=_XCJS<xUW"
    "1c*cz*Fs7yzm_%&yyV=mKb@k&@w<_@oBKfTVK>nCV0sEWI{6WJNm+_Gg5E3`G;QQX=NSFCr&dpj#VyUF"
    "%@yoK1~hy(%}xKQSpN(!p54tO6Kfg~Z%2Pxv(qxJm;lgmf`+O2zfI};`UvJnivT%oqU6Vyzg~AD5zv_0"
    "Xhll?uGrENNP<8kYM?N!<MVdLXa7*%0zXMGTQr6(7aio)$pnqDH!>m~A}EsToFKOi1L(Ao3Gy=b8->DA"
    "<nT#fJM=B_OI<`vHZ90LBcN@*BBG+({72xH+eIY_a#(zFaY0t`WZ2u-`9$>i(+(-3qFa1a=zNRI3UI4O"
    "i>UMyZZ3){c5^|HpWzOJAmin>wv9KDWF!<gC_QhQYF@6R!U7wXRh`hdv_iL+XFnQbA~*i1DKMx-T!K8~"
    "CWPTX(M}N+Wl-!;#IBDKr!T+A!waDj5Ympa_75D@7Q5HD4ntD0?y-}pJ8z6?sd$co^`7{SAz8cQDIAoU"
    "4a)bZXW0fmXChF+Tr)#Xnom*wtYCKroZ~5E3QTc71m^N5*#8%I-LAU@O6`@NdDhiSuldaV-&s^NkrVvZ"
    "Izim%pwkz3^Z`bP+ZGV-IrXyQ?F11(COaaNOJrFdD-%_nz7&XZp$7a@Vn>LP3Ah*H;(#-}AAPzZPmk)E"
    "?#t1Bmaof--J_A^{vSJmU`4?nH1SvWxZ{tkXpZVJBC&pzV+oC{Y8Nb6o&b~R!b6nRCn>WR<zR_AO>4!J"
    "(b}QPA9h{6xLp<PT^OgGs=TR@**`!nJA4X7_A?M?=%@tqKsgq-Ad~d%#!F8OM7=~>n7f;9^0;6Dmu!$x"
    "A#x#VfdsHMPR=fTX-J=xH%8VxyO_ggvDk?Wk-ma*<YlurFOHxAg2y6p8HAXOcvtlhI`N2~Adq<5L{}xV"
    "`%>SruR)uAr;$+H$uUp-wWjB^5lLsB6#r;i3gf2Los@L~i89cB+lMo>BZ7Th^B*AFV~lBZmD^D}EO=Vf"
    "jY7$2sq0bG)Stbh$6opDvfj8bsUPqNZtdLSRwj20@G6_QI-Hz*@yRdD!=*P$AUCzeooC(OHzkMs-Vt9l"
    "OV;<Km4}QuO4lR=*CorN&eg>Y>tep61xqr!TNShgo$yZ(E~)t++|>;2cEkX}XH^-NSa1w3KJms(lG(Yc"
    "$wTK}*)6=-tf9!Uz-|$a&@3EJ5PJ}~r%mspfLi=JU~6u6?u$nY6kT8IzBR?MSUutU43G3~L_LI0$ljMt"
    "RU~iLkB*|MPslEcuP<JG_0<~-pI5YLcDKcy^J>Wf+cYPe#VvlX1%GIp`bIl}eBlHi*OL6|g@;ni3Q4~S"
    "$!|jP+mQTANPZWR$9U1whkSIt;742z&Tz(de%51@ceg<0VhPM1GCF~bX_K1I>~8uVzb9{kX?RubAus46"
    "qnkzDEb3-aH;cMi)cuk~U29AFUp@@CuU1#7Oq;Fb^hxz6F}Y9M6{ZfGm6N16V8!H=Z{RVBJhyogv!qx_"
    "8ELv?)uk(@p$vPCx<Mzw#%&bkc?(t50E9@AuKVhu5=m~__$NMcIe*!$vqiY|Pfq%8*Hz8Eq)%&~z>Y!Y"
    "llDyL^*Iol8|IlYut0#2gZ%mtgjJFtnaAVsA%Vp3g(^)x%H#9V6VoQC(i3BOCI_QWY{6%Xwy7$=PHNOG"
    "66zlLPV>Ho1IW7;4xl;D7_QVCm{ShKQkfM#&rw!BnrJXUZ;DSPYdA14+_!Na>j*i%dovXT8#)jmZ#J+<"
    "LZlht+K~Df7+nQh02(uf97mRq!qvcLLJnPF)>H*uQk@qi&%fEG2I*4@iC=^Uy+ItJ8w=L=Y58hbi91ok"
    "rRLsCIT$wvePm1go#j6^T_4mAIL|{#0d6Qiw;NUp!b_;O>u0y($J9s3sY~3gShORl4o0U~cLsvgK)N6X"
    "-k3bDJez%37kry00P@M&%RMxFGtEF8XX?&Nadtudb~)tbdD85(uE-M4U=4pE6Y`f&ib^9l<OvZ?2<n%>"
    "hHzdscg{?k9Z%v2Kyk!+w+7*K00Rcd!-OCvB?Hu!oj2r1c(bw)^d<}t-^?H&bKYphdO?CQ6s0PG;VZiY"
    "W`&S=zO2g{r$1ix)9K0Vadp*H9dn!vqT#DH9ki1;tP3)2*=bwZY9>wFrh5%R=8bqL(x6u!uKbz=zsf8~"
    "GFxE?<)lKZK@fJkfM0MS@(;zy3w=T>@M>_&VvR!4o?F1SR(aG*HRksao*A-6{`G=Wbe7KQ7Odc=3@hG>"
    "xO#KmRC-Xo>3`@c`;v2-4l&0lBHDGi5X`iZ1jp;5I{<<FuqpL<JlQ^Un-;Zr`ALp!*QmlRYaB{m6x@7{"
    "4`MxlzcI9k<B7qrW7BBvQshDcz2(4yk3Pe7NtSAYwZr-*;xa3!LNj|fZ#b-k2reku%o`O?=y%?PcoXx+"
    "GnFj1;J$+4#bB)pKRR>044Z)?yVsLCzG~aKUg(Sgl=V)%1aJh3%aDApwX!`pEGN{_4Ht|-?dH%GIMF$h"
    "B046c1Lj9m5$afgOp5BInkmF&lEa>Qa3%;TK}fmzXIXMpc}mCVXm<L+xx1kFIc?&iGVHf*aVHx?9*X!d"
    "om#S27FBcOsRw66Ac{Sh^%tGvxCB!6WwfIrlNZIKAX^G7s8?Qm_9s_${~)0~uZ+>*0C_l{H|6uDeBPAL"
    "oAP<n=RR*j=Ua`i0&ELmtO_Yl=0ZX$yuk$RZC5V%&=qi)#|juc*)z|~IW|5DWu^_oGa(relC87!XV1!j"
    "712No9lQFbzkT~$fe&SWd$iC1+%R)iFau#h-DTB`?d;2H1%ffIM~!V=VT2WLB0HH}`X%_1awMVdvXUa?"
    "_t+OPq~5_x*1p`yvXp8%1~A#*CEwAQ<+DOg%Q+Bb=4D?wUkvZwW%xdd`W=k7H(i=vdRgHm<xE@WNn7Wa"
    "%;5$u7(lks^Gg;&W<jlMeyP`qvUvdnNi-5W&L!Uo09S89N<PGALNy2oxwE#pK{m#hKihP-^5K*}FP3Fv"
    "0a1TK7S`W8jvIqH-@9|$yO^oaqE%4y;tDE&zdkFHHfINY4{zMB*rp77e?RK|kUIv_TM5YX$J)4kKS;J%"
    "G*bJQdyTq_rs=>yy2RG~6Y^fH_v!uBx__ig2?I2*8I14#V0`y=q>{Rl@ngV9nZuK!y(#Meh@aq5(^ey7"
    "?uxd#z7Bx*wuWS0L;yopV+2fUX5?eA>4<oC+59f~bxeTf$z&cz09$Nxb%l}OS;==l%+{UdQh1yMdd8sw"
    "EtIx~1cvsc2`Ef<3*20dya%A>J;-Y;&4jXRXg^vi`|(mSS@X>vrs^#S!!@L1N15g!RO0it77t9TF?~#S"
    "`LGw6P3+{73&;VTm)LOMP#o@#a^B`)eztkY?6$n_!|B-orAIc5h!#CM6A;_H6Ti->hy5OQ5-)bh>yaYv"
    "Ufi0u5h8tFz<l&6Z;YRyIJz*8<Jv6s=bx}kkD~26Ep~>s#-VQmu^P10V@UVLkpR-CIA7g3S~tYua3y6d"
    "iei~|CCKMG5A3%Nv8K_1%pTer1NglKGfCCMe5R~8#nSn+tz0~rxD>9z;X6hlcVRl?<R(fUP4dz2AN%ZM"
    "3<@1T%QK8c2K#n~8w*f7>lulsI>SfksAdR;={f{@v(c#Xvg?Q6c(QjCX5L!_EK8tt%>Six5(@hWqN5MQ"
    "Sb2!g^XXU!nt)CK1o70Ho~x9%)M%EOZ8rLFfs;@?tm6Hk3MO|k4MfDA>+bqyJ!opQa|>YXWx9Xc*<^O{"
    "6r41y>tOQ%iWm={-O_J2^__WTy17Pu;&(MmH<DfPL|@KuoI9b&=_l8MsK32H{5shkL&N35m>I+QZMnFs"
    "+1kkCSTM5?ayJv={2I(?1!w?-R!SKB*Xbv&K&X$qP<Y&QSOv^g*|E{R-Im>4;fO_j!aF+dRQBNj9Vr~Q"
    "i(%5A>7L^Gg+uC;1UOPR@dP7#bBv8Cs>i(_yyVihD}5bVZj2Jo0n&bwd+7NP+ybKwEa{*KH-twoW?ssx"
    "_S<PMxO4&tc)0rtB58~ONz*>8TLX?3guq9)Z_yd2MLTFz>nM~9bfEQBcGjXVM%a{%h;^2TMv(Uhh?0!i"
    "_85w-FhJRTJ@@Y6o{um<+V9WVp}xY5w5%W_4J$|_V9m0L5_Htt0Yqe@=ip(%#lS(EB`i1r{PZMU5xGkl"
    "z~%O30M|>E0fKH}ER@Y3Qy{bAt#`y~kw$2az+P0Q7bVy*MjS4Pr*u+?*`l$>t(Z&ie*!O8MHY=iN{^ke"
    "lYfiT?ThxV1Q$z-7K5aDq;C+csy-<k)qqC8gAq{zH3ZK&blC`WWF81+Y$ilxWgHjD2nHPu!rPxQM8t&*"
    "7P*1SLFWJ-7C!-#gN_t@u2Y7f@v3H(f4{1Ic2|3oAVDQ`(zLaUP`a=UOsS&<d0`nKvbaBbpKt1mkIYf{"
    "b_6Ko`RwTI^0ba@q6e^@dMOb~h^ncYQh~Z9OAw@2u<_wl#MvdS9Xv9{y9mk3G}Y`u(?T<r1|pM3vpQom"
    "PZJa}yQs6~+H;3ds3VX#O9Oy8we|q`Tt_>VK<tJ9d0}Zo0hU$CcGoYx0A8=F$03;gdX2zwAq~N3{|bFD"
    "L>#(mJ%sYH^AJ95#$fYiry6O>>D>ry?dl;EEm!+7aNmx6`mFfmMqh}CA@oPrjRHqn-BRx@?Z~uv^B)1C"
    "437H%fFBtF6M)|thJ%HE-6ngcECTl4r;vjbaF_z7t`CrdvJ$nDuu=j{k0mv5oyG0Bo-BsPaI75>fsX3y"
    "W~``+!6|&|V0Bia>tzwJ*4sV>&Kqw@CGhwY<H1mpNd7NvC!e@wS&&`3%~xc~t=XA#ci2~faCmS;P8fPu"
    "uEz=kc%-l=9h7~KOoST%PBs#j>C8x>leSbrA%bJCi^W`u`T+^?2>e6Q*31_J7?vMwXUc6xt3}!R!A$iC"
    "cCe6=5k;RA52Ii&@+a`J9s{!`<roGpqet6yQFjBBFacf|^Mc7pDHY1b%d|yz8)n*jJYfM*4n64UO?}YB"
    "h0G;t7_ss=XE%LAItU)(uemvEE(RIkb*Mc=uJ1$MsQO}_Hcq@hZ)JHA^sr#l!T_+MDT7q)gED`0k5>)M"
    "V0tR(i4zXbh(ZQ8@6%7_UDGBh@AZ!{b4phzk`5m#E_OK+^fWjd{O&S9wS@wpysB)c(8)u{v9^b1S#N;T"
    "7wfopMKDp_2i3Qk9bWFj3+_Z@zI8PU(6$+ea`4XmFIVdX*VFY&3OEPPDhDPFHYNB#F(?QpSeS0q+b|8)"
    "L8ir@HS5iK3??$$BeB31>va$9qY>9~Nc-kxxSJMjYeDEqJ60xV?r02;OQai?5*_FPyt_;VUMhetM1X&x"
    "=`B8%5$<<U`$iSEu|Qkg3)5?Pd%*1Xi`!v^;k^8k6y?0I8sk*&1%Y+X&6kO|({;_FM1LK&)^^3;OD+sS"
    "AiwW#?X)ljAmv^9q)1}Dw_-7nv#nI+emdWwM@fZY8&Zi~Qa?+l%o8Ull|q=Z!6%a!gPOIkl&z1-VI@FJ"
    "x@qyLL@VQ?y0<3dwyb(%yt$=7bf>i^S*8#UuUagdQTO=$3Ju%K&U-43(Wp6zpMyFm(1GNV6_uZ?Dw!!x"
    "dMG;;X<cGDbT>&#AutB^QrSLZwCWPXEyyTt(X<lD!cq_AS}xJ$`aKYD=nOQyaqSj7&PV8n;!*L;X|Xz&"
    "OiZR0Y{mg)PT*shz+KWABk6($`4CHR21pg^Ys!%MUQz4_5keFbINtI=kkgfB3LL<^I^Dp)9+uiU3@<CB"
    "iO$tHEZlz<UBR|1%A&xf%QhuQ-Kb{3?QwWXL4*a%*)5Icx5*i|2kLad1!mz@vtB>S33O)>bXqQJqDz`6"
    "<x$(4_*<^!v_5vlCpRod#Mlh2#gW8>`_H)}txj~i?|I|6D8GdmIPogJtqgxHxoq0;4z7}t7j>EJOWUyM"
    "YG?vmMf^H)rPR$_T)(oVm#m{|^xh*Z5-d`EW{1Y)bY)NoHZx{=4)j<r90Ehhv$phPn*@KNY|$I_fJ{np"
    "n^J*$P|Q=)gj8-n4PkV-xWz{=4>lEFUL`arXl9tH>~DN7g#nk-o(P4<9DJN|)qzyedsh`{!IN^i6tewX"
    "(R2KD{k?N>pM?^f!nsNQQ1DI(rgvvzG(@F)RC^cJk?(!pVgX8xVbco8V@T<H+uVxLu7LdF4sk3-`zE|V"
    "KX<0*4>6hyILA@EWPs{;_i+YS7wdVWc8ovgbJnh^=nN5~*tEbBGN1NV(R3|#$*RB3PC`XV6OW)TmUcf>"
    "JP$6)9d7N4{+xAuw-=b-!qi50?Qtp9-hZklv=D?{kDRgxj4It-%6@PPWjE~Hj!N+T9`OGKEEhg9XO!H1"
    "C96uH%qob!uc4KS4q|IOp#{H>V-R*|fwFz!v=O6KiyGZe{mq6~XDO}*ud5s|UM1;L8D5O;-?(R($qdKR"
    "h=ILdjIp@12)D5SY2eiDkJizBQefHyfzW`FBas`h?lfN5A`f2%=Q;|+p%&f+*9lkVXH3w5G7?7sUZ%U7"
    "y@0z6zJUS;xQ43Q=_=<&9y6p-As>o6cVUZ$rKPSq2`ob=Yik4sy?D8|X-#(udIrOzo4vt#)e6(759L3R"
    "HwiuQp=s|rWEPm|!4!Hme;}m`k~=q7My+=?L9PlP4f?%aVhteV4B3-^1oreGfRImwA20AFio!Ei6!waV"
    "lJ^%VlGoe*jzKC}m<uxtH3T?7P1_Wt*9<e(N{)}72o{|a5hOh#n)uU($(Sx<0u>!Y3sqf43$xvkDmYqD"
    "AnlVe1;+$xUQW+NZ(&Uc)9taEg><HnUcLD6fMh;ct&0e9A#-5Mao^<W<Gz44BR6^iI2k|bn`}Mln`}Gj"
    "Gl<7dnV-q_<G)BVJ;~GKyyVPP{w(N6)7~go>lSP#bb#7>cmuY&O*5-{jq<w+3PIO8t;MTgC&i;hyMMU{"
    "Bn-KH9Qd?sa!?b{Zw0^YUc#ads;212QF<V{KcWk%2O@IsANL&VB_yp4#2|*pSLU-+X?zxIh*LKwT_0VY"
    "dog^7ONPLr!spO?(>D66hv+lMHNj`&n&7ihP4E;Nzjmk;9s!e=dU*1kR*O8Y-zWzpE5c%;w-`k78iPs3"
    "C(@ydTVOQ6<M%LCOkN=>ZD}1$@=~zX{6fLW&T)$)nQ@3jo$%48;P3WF!aNd?E83(tMi6>^J&N>~+53Sn"
    "9r;#4poFNG{}w^DjAHneLts1}7K6gBKod2Lnbn?8DliK4N#jKu3$L_+PHkEjaO2DV?bAd-4Xf6b#<G@-"
    "u}?j!D`MOgPFA$QIz^C+`ntp;Lg0rJ9QlM_ItnR6;Y<JiVp5<+UWb=Ucu-b7&dA3!$G~|>=-D>p1;(!Q"
    "d1^npYUUn4Db{OokxYIUjd>qP4L)Q}6hTL;U>%a|-skt_%_9WNT%E0gF%*uM9;B(Lu~$5X0*B4U*iM~5"
    "(&S+L{Nv<|pvIFYYgFyepvd2R$RmG|zV}C0_*ebLE{QA)l&5l@%75gkjJCSj3Oak|d(t~!a4wWR0{t5%"
    "^@&&<whVREhAuajZBs72-om@OQGpe5e_e+3NwM&0c(<fKzLYAx`#TyM^?1keWrF*=M@jEF2{rS{2?Wnw"
    "BzaVSDqudSZ#?|%tdl$*a-Zp(rhgQ#d3h=f{3x=1v3j2f;dE$Fd@x-NlY;fKS}g_9ZMz`j;W+vFC8(}P"
    "P8;Lgi;|>@ivE}GB!;vO8UI@4Jc9HTsdpx~#;gv@Bg=oeKAzpdR0Ih`IL8UGgE0(y3hyWwc61;lr~iYZ"
    "x?RUdM1#`d{vg0q@5H!}m^Q<<NN-?ln>=er2pD<U%D!2%Z`PQ5qySN(7?HVye{*pK?Q?c=i=B27b)nE}"
    "&Ja!hxxN`iH=fRReJR>YBxpG&WsHxT=I*HWRbT~(^^K_?F-w~gF3pDa2%knhh_~eC3mxOuH&WJSi3G$>"
    "DJM;RUA8M!SGaFEBt3$G8aLG^2NVXCVLO3dbdIkh{7Y5;bKJkBKxenk_1H922E)%jphGmaJm@6yoT~kz"
    "<{a#_l+Cj>AvSov86tCG_u;gG0S;3cN93$+KB?b#%!j!0Y`Mgo=Up%UCs}b_=8L!1n7aPHA=5%qhF=u*"
    "aQ1AQ5WY3D#|}+*f30xuX?y;iY5M`A*&k>KF<K(bYGc$w=}=*;b=jKiS<&CxtZP>o1~7C&@Q{?n{2}cn"
    "3KaYaVxEbEu&oGSuc~!J$`nh5U`Rk{C2pe%!bnSa{Ep%06&9EI_%gdJ%q|Omfy=^R0r0c=tMJHk?w`jd"
    "bztNF-3gv&R7zvihJq-}z(#`!4fHlS%qM*Jj&%>b$J7YQnOR>v?)2nWNwy-6u*k<hR7Um%V*k{d1}dz{"
    "x`5AT&YOE<*&#CpA?K`@h)HOj$)Qty?_~Ek4+oHUw%<p*p`Y)*_Z`UibS(6*7n0;NuP_BU53}y57G*Gh"
    "Fh(-0twy4O{Og66V2LQAzlw0G&Bvb<)79sK3voFd<<PE@N85^^P9796LzN+7hn63QE@SYXD@Kb4c=7;o"
    "C?ju84EV;1oWVrydpCw66T~qD&n(=3JT?Tx)eH_*cN_Ad?=aLS*~pj^O!^(QP0)=G^=ZQEB5Q+5>%;|h"
    "9A-E4R~V)})TwUW5^c76f4bc~if8J5@lB3twTHp9T<c&G*!MLM7$>gq@#nEFR^<XWK46$aNZtL_m0KcZ"
    "4zEwc`|A7X_rq<`ck|n_6IF1a?A$xZw2OSt_Ow^z{ms`RD%+YmrE~viQXFh}5mgl<b%FU5%GNELLA`5>"
    "D>Y-1ENPm*2oYa7#BMYQ5z2Pu0HOUlKu9MiaO&a+Cdb+_3<Ld)zLGGb?<CCFOX+h>)PPa^)(6QlVH9%?"
    "ldkASo*LHVO%Ea{nd|BW3>);wiG}<a-vm*QM4e#28&@&*y(C55U*i780enO5hmE6S9W}$?WcWIrJytv>"
    "9;3e56y|nu8+{V5hyDY#;q;rX611!|ag9%k#k*s2wt$-;uC})dWx8cc5^oan4;TU*Q?4&2Y_csDBw@wU"
    "K#HHHt4gPbfohK!Q0N&ub0QN!Q$NSjATB&CQ#t53ckAkrtVAVn1*$;8c%$9tc+0jG(PnPLhc*vO_;??+"
    "yQKS~FjQj~%V)yirF#ue)s&be!N!3%>Cvx*?gyHmZQ5&bOvm<Jl)^p7Cqk=e!up9Lk-E&8o`2g@R&v1_"
    "h-^do84ZEr15|`a6)l>3I}INth8~hM<W>YiwtWfKlaS^48opxIEbev|n$oRvwswv!O>w`5Nqvj9CFM;W"
    "d?^SJIrFu5Q?Tjg<ysjx{q?3MJjWF5`-d!udZH?@-JzKXna41gmgf*GvxPG{?Kl@E8RrM9VSejY=IyuW"
    "j45Qx6$f`?ea--9)0>bon9bsL*RhK}%J{of%CRpQO8O4CsBhv8kpa3Ta=GJzXCUXokO@JtQ_rVEKpG|M"
    "FyO?i@*qR*D10nW2E#`Re_u6PiJ@+0Rx&tZDM$D>2E`m7!{|~pfnC&B{<S}ywn4uHvaW4tT$t&$Y&dXm"
    "%}otUh>m<=HKC7YkzaTi0=YvGZnI*}T@F?cK+x-MLlJ+geNsH`8cN9(<3lQ4Fhu-=Fi6a|^(k(q?6kYp"
    "rrp23#>)-7#e|%m0{hh=O*(Texx9h43*?6l#XeVQo4dtdxiy=1;dc5SqmR=vBmfy8qPXoj+<?RL^Qf@s"
    "TNHXvMo!4iie-qgc1BLZ;P1TQuYi5TzCw{?vAQODBgS}9FOZZ9gB5z>5BxF6MY6>CMSRYe@e$-1gSF=I"
    "ORyQ?+6d2ECJj7R)<}~O`GQZchR|ulsgDw>sgnauB)$RgG4Rr?eXkmEoKyKVaK8!`$u&mAl4bxM7G3CK"
    "1g8?8fep%%CxNIWLC~X2T=1mm+wy^7Zv`gCs?p;D8@wptu>xpVQVfXWvH~2GK5r7%&jJUfXA$G>AtU8b"
    "+KkJg_%>Q@YukKGx2Pfk4oat-gMkgp;zY-dATF)Y?d5@423Cal*YQV9fk7=2ZY_FHV1u$hS#3=VG9{Ds"
    "p)>{4d|uWi@*vK6T*7+pIBzuaghwSHyg)5$|G-ggv3rf{>K+eK3UsC;Q+IB?^I$P(@zh?kAdFdoj;C-i"
    "+BPWPqlG&BAS8Psn=KmO3IU0Z7(;^280S?W;2cjOQ(%hDfPg0c1RTfWuG@9MdoMj>&$F&xcJExXLKQl_"
    "(lw}PA}9E*b@q6gi7X|%{E~iT?PFhnaAf$zo=6Y@WU})i?vUG;E1{2axC=y?m>Q=3HDzB|9Em)1j)9qo"
    "$Y<)Fse7jGnYw4{{-siPGLX+CK9l%N;xmcQB>qby@u<g<nfOfMGlkC-K2!KFk;0!|{X;JkGJVhVJ=6D0"
    "-!pyxlIS}R#ussCjD~Dk8p*p=-mUU(m3ONzakt{VBh&ay<1>xVG(OY#FNMa7ji=Ib%lqqiAG%G8ZeSLu"
    "qpiS@j<<=Xdc0}syieqPBJUG<pUC^f7by$0&BJ5x8kvcFCi0ocXCj}8{Fg-JQ3A+pe5UZ3!e<JfDg2j6"
    ";R#M&Ua_y>4G%JZ@EoXHV<0VpiqlC<eU#dci%0KelhW7)!KE3a(bZAwVhFy9)5E41zeV0N*tsh@-Y|@#"
    "2X*m4p~$gK*?(B}AC~=xW&dH>e^~Y(mi>oi|6$pGSoR;5{fGVf{=?FZ9yj&u)HgHbnJLdqd1lHpQ=Xaf"
    "%#>%QJTv8)DgTX_^3059W;`?FnHkT_cxJ{kGoG38%#3GdJTv3J5i^ckS7yjFL!KG(%#de>JTv5(A<qnX"
    "X2>%`o*DAriXo?MDRbnRBhMUp=EyTgo;mW&k!OxPbL5#L&m8%0!;w?JWsW>^<e4MS9C_x*Ge@2|^30KE"
    "jy!YZnIr$rIPy=KA<qnXX2>%`o*DAYkY|QGGvt{e&kT8H$bTz_oL5n1$umoyS@O)1XO=v(<e4SUEO}<h"
    "GfSRX^52Lhr*F+1dFIG7N1i$I%#mk~JagokBhMUp=EyTg{u^-Q<!W6y++uR{x*WYON3YA#>vHtEFEM&u"
    "rtq1<X9}Mwe5UYUDusVvy8DQ_>$D<3h&GC6vIxPG0(>!_^6_RcZRFhPd~<c>+FfY909bxLQ~*4OO<$G&"
    "<il=x)gDZio#j6^U4PKDJ9S^e*AyLpKjLtv(#eBs-wJ4k@+pHz)S*+YB^^Hz7$5#9=M}tH!Ln$}1-|ZV"
    "x!Qx(LZ=IuMC@7l;Hq<M)i{*s-coSu@^3!%Bc~2sd2`#_^vMb5rW;sRRYSpBA$xZF*p*OOsKh{|vJd4_"
    "TSrN#>LVUn!1%Ym&)VYNEIiDL7-@%$7uQMA-BDE8+X4zu7gPla&gVth@iD@tzH_w{;;WV227}Tb9+x$5"
    ";RkK8ayqT_IAN)|_fifT!62-v{HNn_#Z#OG%}>sAyXfwN@^ectQqXCAP_|u9rz;=jz4S>?9e>g#Wu@(x"
    "`nfo@*G=2+)Qj7O1L;!g0{c;geg<LDiIcOZX(LaVI`}j|C;TpUFHAAK$%sqP0ew{sfF~s$#|+`qW&oP4"
    "iZ-n^TCy-FZd{*PvdofYmMpVmnI-#jSh7;?*^su=g%)&s-_o56?sX1Wnd@Rx^#=YD!3V&nEN611;rf%}"
    "p<HcN22j>J^%B4lC@w=2L~E7yG@CVY0nnPvNCid;`{oe(C5)B7_hjav?;D_dbJi$m?rXa5yatZuT)vHd"
    "=M4hsl43n?_$j(~P}b?U9sNUBKreamfHvwK|B-kTB%emctJF!DI&4;Y_bH!;$*FtL<XLfJpTz9NS~D%o"
    "7GTUItKEfZ?iP)I>Ukc?i$Vup0E#k)B=!2l-*fsWK5{vf8Wu(0v`RXNPrQQSbnf-?#jdNGdr6<xKA{X6"
    "F;L60pTn+m<Cx2=Dgz;owtmzLcGjEOw1Jmc(k$^B3Y5p^qbH_KQl;OS<(Vw(B*G5g@#;jGfJ8ydix!Jc"
    "47y2k{z5pCLS}vI`o%3RMwVh_A@0}Rrgg$K&<!<DoSojU;Q;bNMF7ot@^PiwKDlUitxPbVr%|EuG~iGJ"
    ">|+J2l9q`A0-?({t2)dItRv*koBJ-R!1oD!Y<aVR_2yA8L>j<d&A?88>Xa5RZES7^`(ot+<O>otQTQUk"
    "kuKBg8$E1*F0YDpXCO#eqzhu;jmhI8w%LbuL4u?LpkFEV^Tk{w)x=}&l||Lu@NR^uiHtJyq0|BA?jJ-m"
    "uzK^1ur9=@u*OKo_ua>3M}p`9NNvsP3ihZ6omzmUfyD~~{3s|wcLi9huijH>qHc_%m8Z$*kxaf~7K8YE"
    "m{2z~2mb|hXNf)S$q=NcdOgE4OSew}O`AjJ5zgHw*V1TID*n$lSF6&3=#{YL&}Bby{<0hX>qW?^)-BQq"
    "+*M7vu+<u%Rysp1ihAL&k(rwu4)yV55888u?8Coa_(LWln|p3ST7pO*PZxQi3=cKk%?hS0>pnpp2W7<{"
    "1(lK-+orEdKC}L>Z%RL(gdZ1I@JwDBzx9drFB!4lkED)YqO_G|G%L*<gCqw$h6lYwie6S0ghI^Xwh0$H"
    "n4>;yS8{OCb@vS^&1n*goYwT(Oq7NsU3jM~JpVC-=YxvrOngvdk7hoqHoM=T3y=?)7Lfpi3j<4GcdZ;#"
    "f`iu4s;!H)DC@$?$jjwPS)GM4FRNz(JPY8zV*#A+h;>L&6<e)YU<aV2-w({iZQc>`j*xeRyd&ftA@2xY"
    "!<y6><cN)a+3JXr^vDT}8!sI?=WP~u;p`U3WOF}t9S|`@P*);oUR+%n5cOKfA2jX4#YO1a*DbZ5aCBYU"
    "<FbcxT_#mSS?^?7qCq7|-|!p81T_^&#D}FY+gx!~r*&{Jkb5)hD0)iaX9%4ekRc^3OUisydp$DI<7*wA"
    "Lx(^|n)Z<~;z9wynkVHKSjU{#`Rd=5&m0Fc&@a@Oww`YKu3S1?;fGCI{u33mD&mS$w9-pL2AybOngc-0"
    "ka<kd_d*_vA#H_z*)7`KHDg`Vbs+AEhL+g+H<h{drJQ$pBboKOdXzMIOxchUgh0q01t*W{PeoNOB{#)i"
    "_A($4zD@R-&T0Bb*HH>Z!k={&z2H?gX-ir*^lq<rNUx+KWc=R=>_gGkS;>EleDy$CigwBKLB#L2*O5mN"
    "oG`K-d8>JKLLe6xm@2yk+sW@kV$JSrV3U)Y>4xn_su4#n+!XTrVaiSUDq)9QDyWVDCFcS>#X7_<4oxNg"
    "g?-IQdpd&j<g8@IK1A?`AODeNCj9kTu9%mJ4|n!iueE`LP@f)9nIyS411G_GXv$G7K6ZSUvmp)DRMv}I"
    "Qx~6Ocsm>tSB<_iEgw-2-$5xafN26B6pLQf>{&zkKWUp)^1#L&i}#6eRfIWWs!){SS)CW<pP8$rdDAvG"
    "c-kgg_Y(@T$$?s)H}NK~9r+8@yK*-Uy7A#rbVPu{Ht4?OL7llFF`QhgiW^cv$dSV6F1xgWJoY-Lyjncv"
    "K$enfItK7DA<lcw0t@9dy)JA2AbDf)#mMmu?~5OUr##)5CiBb5ty|p5!}F-E^Q5iwOP(P?l@CC+(eq2z"
    "?VkD5LIANPjMJlefOw?>$|c_k0P)zzDftke3DqDV<Sboaz^1$P3<2cNi)GnZK-8a*1<LlWC6_>$^SwK_"
    "y^EQu?0ZFlBn=h7U!Rq$7|ss*9^SZL`4juee$@LR$4Wa4qVrztKyBQ<A0%5W8mawDJaglw&~#uR*_$ZM"
    "hdhs#P4BPP{UaSY8K8O1V0`xn<GZgTmDH7t9|K0p9G(;{J6{q&`~;7hwi+RGSG3LbbpX7#H6-&Q0+<ad"
    "M!=+IkvayOj)-TM&F{KT!$RiCWFAHUTg(gdocFVJXStMpIf3F0T>_;|Hi01noq)n*x4_NS$a?^4-h+Gd"
    "(o873hW4YSvL7!MlQrM$VQPtnFm~K!GR;G%#OG}-9+*~R`WSaI+=|Q|c5*3>@mMbK7mm1XC=SI%(U<Zt"
    "KifQHc3WQe;V5T-(qkM(M2mig_HuMKju=_z)Wd!YJBb%N<W(gMH!p6@+X#_9FJQi6lsCpt0Pl2+^Ej@}"
    "Qh)vloAfB!zSCl7==Lu3Z6H>ImU;}C$vL{P>QkJrZXB%};&8Z<G8VP}u&6d&`N{ctV83;UHH{8r_R!WC"
    "!0#=XNvia_P*$8`>HOJNE}l$W3fJK99ix!DFr9I76D5x(`RMnLefBX_@8V~9hA|Ir-_G#xh0&~MBwmgW"
    "AEC?gAsD9X5U3p!S1#IfaXU};j>61)ivV+woz6)pOq!GM^m6op7%LC4J|<~3Kod|H7Q|C;dahF5QlnXB"
    "w%O>z1x|w8u!{GCDwy2GG!PMcuDk1-^`NQI&Mknkm+Ag(XOr2*Q*hESJ(rA!&u;0rAoZG8rkiWjCw^D6"
    "bR*dnPxR#s$GH=Vpo`9m4k@-2h+ikWV`w<PLKwsOZMnFs+4ZHz9lQEQzl9-KrQ7*bl$BUHd(3DBbAYX2"
    "nV()?^XV62Rz+3CT_`+mI;;Zbs_fY4-fqiou5iSnKH(i5cPjgEfQ}T7+r=>H&vZ}m{K6r1N&+0In|Oke"
    "y*b9l6xHM24_<O<+m*hKjy*?-=KyIx37spG4wnT+8(7jo5pD>NUd+6d_rhVPz2MRbAmHKdD~O~q0wkvx"
    "Vci;Vv>*gNx_yg#2U@g)Mzzin5eM;I90?Oc*P>Hd*p!Wkb(V-mkoSjPl8o8*7>cbhK-qmg_wM1Ik1#;m"
    "@6nNqff;F8K}H%@kVwFqWly}&QEvwjk&T{%hXoe{2W^(CTLSp$xzo1Iy{G~X;G#S@fU8>D06|KG7P{NQ"
    "Zg`slnH6uF^~j5j&>Vris7x<Puwjh&c9f@dQi$22vB#~LOYeUIFPe@PjYCS0A<LEEbo-*cE5XImqQxL-"
    "9_bqd!=6RDnJN6N8U+tVL<!UojJxzWbYva~W^5)zWMv!|$p{7=4Z_=>F+{|L3>LY8f|#{pIXi}j#ZSQG"
    "pd$sJ>y#mAysFtdhhNn`yQ{rP5Z+DjG-T4WwTn=?unkP9qXl_k86dK_KR)HL94O@Z?C9+Bw5H1}bqGIz"
    "?bOSi3LR@d5>*pbNx2XNL3#xnA0FMGUDDdY6H`39m#j=v%^o!EJzxJRL?(}Bb;f9(CMaZfA>Fz5+*M7n"
    "j6mp4g#j{{(EoQH0H5nxx#>lS-4GxzENv*jvMSwf`lT1Zc-c7w^ZnKc92e3MELWgI1m1TJp?vB*gqu50"
    "1EV|2A>#CI1h#hd5K1?tW8l6W`E<E19Y+kIKe}!dIMV8tdT(h*rbWf|2oPm(+y?;s$OxDK{LU~OtQOdb"
    "$(|{TfW7xA<RAqcrhuvI0|bM$$bpDoDFLR(lA^5@;r3h)oWCe<B{){@k3gvIFjmwXktOgc+T>TF-(?Z7"
    "*4sV>+E@e(k3TUU3?+#ac*Az`iCdP%S+UXe$oZ;xG})PRci2~faCmS;P8fPuuEz=kc%-l=9h7~KOoST%"
    "PBwfMMo^VPjb2FvkCjX!lu<N^;Hq^(;6y>e_LZ{rgPH0PeB+*y5k;RA52Ii&@+a`J9s{%W<`@PqZ%5m8"
    "QFjBBFacf|^Mc7pDHY1b%d|yz8)n*jJYfM*&Q(jV*{!#Hl)2nd|16T-^bOscdx%%>=d8IGWB_hy$|f>I"
    ")V)KV-3t0VM`h}Fo1i`k(8GegfCYdRO&O$S0+i7p6ZDk#A;&m8BMKSZyiq9ikZF^YCv6PPoYEDFq{D}b"
    "?hI#wZUJW{G>QkPu}c7ySC#D)I(Y~=)=<zaU)yu~VjcIc2qvm4p!ONF!^>TG!JUZAw~kawY%>n!;GO$l"
    "loklCr|XxbWl8Zhm;;jrn-WP7q7+No_a;zJf<J54oAnq>WHyPdVz3vT<KRB_(THm~q<!-;TuqCLoFMe1"
    "9V?SFcl29{OQai?5{vTzyt_;VUMkSvx)%5sn%;BP?m@WUMeQ3^*v0~FaW71-<?R8p-!E>56^8TjOS1Fw"
    "!fK3DJrM-f;&?_T;!f8!ixRC8Y_08zzxM#?0|?~z{jHrArU0aNs`92@$sT8s#CmVVqUw^ZRONm;-=RlI"
    "gJBy|iCt1ZOQ*~eCn%LdE;afKIUKFoT1VOXs2o-T#H5=RpGx!ub5!@%yQ3}3WaALH@(MZg)7q0PQwWDw"
    "y~>zT_xSw^eNdJi#^MT#$fMPg?E_3N=s<E$i^ek6^vDz^HI$u-H0ZD#NMEcI0%Kq=mF+Xe3M)a}V)UCu"
    "({fD1h<Yg3a;e@4pfk|Dmut7+aXvyn6pxB$PK(WdWMVS4U_%@z6RdA8>5P#~8H0R?B{&153e62=$b7FT"
    "c7zBaiU}NVc_7H?N;3rxU|yYWU|=OooQIcH#gVLVSVHhBMOU!ximfAX>9S1;Qa7p@aC;nkN)Tbea&}9j"
    "`E7E>?SVQSL^sgGt7g4^loROABIvYS)<l;yQOc9sZ{%;emeX2e$tC587@MKBIFguf|2cQ0R*60^JZ~Hq"
    "<+l(6hf$C`<sFvcuRTS2%bM2Ru;fKuCi~Jh>;VW46WA)^*R9bwwv+orU%#@Ym#icjG=5?%yV(+dckFh3"
    "SO_*VW_k|vST7s`L&>wY^kka^f1+&B8)H>9X;Uh24~ltenvlw;;<q8XT-@TLm*{Sr4xJMk6f`r;RQ5MM"
    "mvP9;2!+QSe4KLCfmG2u<2fZNcv3ExLbjhPdXB%YzjrR~vrvLlI5#B<9!>8q1RRY^_h_{(tRvt1yu|{P"
    "8pEa)usXBvZF4I|y8`lyJH)YAmx%ra`nfYbe~8hjd$I+^OGX`yCAhj+&l~cw9K*MM&e~NKogtD>cl7f_"
    "eA-(@)3w;87(Loas3>XTQH{1cW<OLs4=&0bZtaTxTwJtoEr4<Dx?7OV<5FsT{!~q~-mN7@Wg9T6bayHH"
    "!D&s-=e6VHeh>Kn0+vgNYj~)4U&*QxD6<M;H*aXAqJ!8PPiVpK;~0b;TA=WS*A9eE;#s-~HM*brn+>nd"
    "Qd|vQSGh~_i(F!qTF;Bo{TuhprG(7YV`&b1id1Y>=tqli8w-#IPTl@EZF=Z@%l7yJ(<TUn2F#Hj=?1Jj"
    "jTg4a!<WGiwgPdeg?GVq!j<_M6EvWV#1Vj(>F#DP;4Xt3?|=cWp{jPe%DIup3~5xzhvLp%*rH)+nc$a)"
    "a&E0_YXk<pc)7P}O?L`<2E*fw4Xoh2YK3Xkhw`7un}nYD(6o0QG7HS~VCuA16I-#~GitrF$t9bF%z}Qe"
    "mskUcJXq2>L<IKqAb^lhgdZ>PC5pl`RuuM%iIVphD3aIP{*FN^S(pnm3pE5dKuy~eq}L2H)=G|#o(LA5"
    "6A>gmBAWQqhRK*NV*(W&Lkm@1Mhmmukt#S^P$2D-F$Kp2YF<vyMQ>qE2-EGcnuT<xkY2s`@PK4KSgnf)"
    "av^hI%W>c2>EphDHX}EB0yr5z>6>gl>6>gj=`)DOPMM#{_T#@uGd;=E<Gkd|RsJmKN7LRYSL+sRCUk(>"
    "dw2u3x=k~ydX4hC3JO8jI<3X4U?;_+MZ15w2P6!+d>r_+Y;sT&&~F95?Owv74yvZ;$5DD9x<8@|sRtr*"
    "?;rOZ>m?+u4a6XZ$5-aFRB3z`Ylu@fCtV+1oqI8Sh)agRqQd9Ud($@htB2?_$2Gxc<C@^JQBCj^8ozd^"
    "6dnPSmwI^eomPuHuHPsJBrC#VqPG}C@*0Cl#wXIDi(6ncz~lEYRZLzXDs5>UO!88&)%-%i$<A?$BbjlC"
    "M4j-_r{M4QN5VW3kSp4xH%1V8eLafwm)ZM)FCF<-L7;@Fm;V+)wTxo;l|x`W9u|Ybu0RttjG5J*Pbx49"
    "^hx7I8w;<rflh5&7jWat{_WF5f$ge-fkn2^A6T7PwV>QR!|n;jGr4z$7Q<}&C(JLB=K^mDxa)!vQtrAx"
    "y|HyLk<4=;oeRXv1V@`<Eg;MyWv0!JKQ<-+onH2C4Fc`}2C|NaiI2UcWPsYT^F~ZdEQB3<hh~QGikv@f"
    "OI4f>DglH!r{lXAhOg`rm<?fPrV0ld;K&>3qK<=gd}6OJc+TFkc>-n5UFA?v@(vO~)Mk$oYMx9+KzO#t"
    "Tb;VHz^IpaKt76M6QME8yx9bI7}n#T@kn=6`_MhXsb^3Nh&~mgy5U8w>+qv#dE?=0N6t9c-RrN=lgYaK"
    "T7JL%>P66*q=>bjT-)6?jal6uv{T&|j~(k|q`=z3@Lb<ql?7*$eu<(XKeU#vNe@s=kO_lgDf#e8(6hC3"
    "%gvg-ePDqHy0pEsC(t0K$wPRrBn8PUBHp7J3nzrVcU6O@hqD#5_ZDBHPxwAVLg^J>(td&A<`$EX1I=hQ"
    "H@8}8z*-0|01LqhK_g1n19}SSUu6xmeDfkK9)WMebC>TugO?7s<Kyq+bcRhf?I-o(sz=sJO6eAZ>re%O"
    "w5xc2sugY~+5^rI`$m`BztkjO$&EjXL7QP?m>+y1=zRiTHRz6RtUB~yKz4Jh25v3JW3~QpJn20RSmTV?"
    "jX)q4-lM3EKIR#Nur26z;8XTNzFTR<xd+v)J<P=@N8flaNq&c9X18rw-%*A;n7<`Yz05Cc<riQ|10lDL"
    "yr&I9aG2<q^u07g+Aux?JID+w^hGt)C8qhPg{PscB=5g&_6Uo(>e66jXcD95G8b#F)!DJbj<!v`C=+Df"
    "OkDwcNv}7`9<Gkj8Ij%P3|z>$wdlnLeOyP~Zq;So+H0n|^@Tp66)3gdSr%(#)qoel2<RT=skDd4j6iKA"
    ")@I7&X=G<qZymXB{y4FsbkO7kHxJ!#TBDa@_qz#y9o!~+=ggSjQLXsJ-Kly=l$M9s9(id0D67(2YvxfK"
    "S&-RRUiOujedT3edD&N9_LY}?<z-)a*;iinm6v_xWnX#OS6=p&mwn}BUwPSAUiOujedT3edD&N9_LY}?"
    "<z-)a*;iinm6v_xWnX#OS6=p&mwn}BUwPSAUiOujedT3edD&N9_LY}?<z-)a*;iinm6v_xWnX#OS6=p&"
    "mwn}BUwPSAUiOujedT3ed4C#TdH$IH-1VE5teZnl&6n_0nK^ttNK^jqebJVM8Ye<cr)#7s`W#zON2vF%"
    "?Zj|jlVj~*W4Yf)TeRNav^iV^+Yr|?JG~4m?9|$oaSqMoqD;JVo?fPT^EIcJk-{D1BSLfPRs10Nt}WKL"
    "<-#BRomz`E$axzmNE>S-$i<dJ0EkR-AaAT)Fz0#9Q)4j(8Map8M9{+Hys>%^STNqhoY&{kjIT6eo=*Kj"
    "`>dlHoH5Fd;R^CIg^mh9;7u=wjOvYtrDYB(lAR9=<q=UTxFpX}dHQ@|)5i~5CJtZb=+ZFd!TkaU*Yt88"
    "-!E`{L$BuH{St?l+NBOW4cjK{7c*TiU!3EO4=Z!$N${mjf~fEEGXEk+Sb8dt?iV<^(l>c*e@A1>dO+68"
    "=dQacYf;^20}NK)L08Fj^>|u4^_D}=%k{i<6Y3uNoqDNWHg{TQ6c7=4)LB5&?=1gOEW}P$9x_GnElq2@"
    "mymN%-tG~hSCWvtSbx^}>c<%UVBv|bR_C2%Fy|3xdn&4azO@d0RDH4V)Uk@4-oBV`C|?AB>*S)&=ohml"
    "9QsprMT=VQncMjSsip0KOftW~0gmI}<njH|#@BlI&!hXrjjng0pU3u#8{6QQJ`e7fHn`Ywa%_vLCwe8o"
    "QH&xOGU67{Y1pEuRA#+@Pr~fDF#5~o&3}8YQA`+fJdM`S@{wLI!0PV*EO{F{a%2{3pJpocWl|~Iz&yrZ"
    ";uvdV^5}kvqbsk^gZm{6t^{~1TC=$agSD`?bD>|hzmHFyEPrI?a)i1346I}L$~?ioAlfw0Xch~mpqgxc"
    ")MS~BGxa{rn9QcL#y2(3ncvTxiHLzZ_!8qCHPb;SRR7`h^7d+Ga*3xJ#}jN|1qZOm@(uH4w`Nmmoo?v!"
    "gbb9-JD#R*NA;%ydjIK7lw9fX*(}aDsW60xj6j#<y^odsV>sH-@1mv77TjL5<hUUTa<6FF3D^LEp7Lt#"
    "kteV_?7{De5=YO}a7wo4PZeN4YJ(Ex^|fmqJM&MGa?d^5`op4K9?OhNaReXjkrP<v<(mAhr6~43K86ve"
    "zbROPMvfqw>wa6)X3eG@{Z>Y783;xm)mu^H-7mQDp8p#yoAaWBnR~kCSs70lj{`1aJH~&}5Qwglo_P+6"
    "{EXU9+viLCjB4PMw-ljZf8&^EzT{_o#xvjW{0EG-p5yPV3iN?@gBITE(U1L&97<q84$h{yow_f9o)sO_"
    "ICMz%!v+BTqs5^0^l{U56>L#QtK!CSCH%}34HvqV>&u1gn`e&V+x*bK!8r!4yAqNpRdIxOZY=q>LEoOF"
    "O@ewmra^(CF4>ZqeW4*;1!|1u$NC+ZCT3XFS|ID0Uj|K^Lk`$@?qL4+IOVHJvAA`t(6TBmh+lkPuH8H6"
    "VcK#2^+J;DB`L($=KM}o9o6DG02dbl$v*?`Z&*|CDTP`%tTQA#<+QO5r*z*$Wg=?FV~6@XZShFv=g^Yi"
    "kmKAH9oHD%z1M86f`>Ze_z1h0U5jDu^<9mPAQd6<EXB1$O~D6i>~?k9i2b{|R;A{NwX8R3v->B0-;5og"
    "(N|GA$2(4ARH`?uU3Xi+oNYPWC<3tqg{h;wPHGFIo+UZUM6wh;^nLc+A-QSO(g#Qu$cW8;a8!1VwyZas"
    "s%Yim0MO?HM5_o8szoP8j!HT{;)xh79j)D~oyuKFrPFbZy4-hnMONd)c9Qqj5Jw(;K?=>mq{!-!Lf_w#"
    "6k>$QDN_<mqU#p(BxcE#3T0$AN>&LMrdbn`f-|+~5sX=1&2vB9h^JeGNRnLN)kP%{?}0Gt6Cb%;2=QS0"
    "kDQqbohMI^l0L0{0y_r%@?kx=J18L}Nun|k{Ft5kQN4gsSBvv4_QbV}Ni5~@`RIvhlT@h(F#1d;f+-Os"
    "T~oiG*XZ@&ec6=~kx52-r}t830I~PN2&6J+@K1^)m2ziJW4ZV|b>%aZm_wn2p~N~u?i{_S*$RTN2Mo>4"
    "1{R6+c}Om|kpdeSi6Ry-Z6Y^`<aaheev8<~<v-od@*kV758Myuc_{J4oS!$w)kO+At;z8eI%M;{#F-Z*"
    "S7h}KLr_Ags$$(42vP&-f*5#X^5Qn!XUR>h0YJY}>X$`pCh{8gvrJ$!fz1Rq6WB~(e+2@o$NbiAMSPK7"
    "bgt!NV}546Q!fvjYWW%DbgA%j)dXM(r9>k8rf=BKDR!N%V}!EPOHA!<s>=1~wo(9ket=U2kE(UfAHZ^2"
    "@_JEfK_FUY3Yj+I(VP2}!I>(iRPhU0;y-_x!Mvm}YI#!TN%^~(l;Y1boFdL1S65Bdv8`qB){Iv#8jJB_"
    "?L!6;YcOfrHsuWnGH<4?0M4;jcjX?g{52!;JRBTMdiiE&b+(#$UI~4$YJdYB)4k#`6gX@)ZOENK(&S+L"
    "{Np6e)EE)Ka%G+;bBm^4hCI%b^u0g2qO}IWy<1D5s1Tsa(NwYVquknuYI5rfeL^cxrekMWtTD#No?8Ix"
    "RC$#5!sa17jf2Kro=9OL`L1D&vfMSlDXsqnR5{Yq%EK0&;QPKIl_h`vf~rfXqsMAZM|Ia1b+6e}?}>X^"
    "oW15#rF^QCPnGhiQa)AstfxvqUGu4Zrmva4X8M}x>#s>)gQF^#;f5Y*mrzVd_&BSiJ%C|MJ*ogz4e53E"
    "0chIuR{~LkjxdrU`Rt<G1WNmJPCDZx#c`%yA&MuF*Ekyv50KtQ$Yvdo*vn#*6@a9l?$`Zcxm-G)$p)%^"
    "yVQ)wR0KKmjKpHrNM*we)o@XFCesNKq8_>cl9L6FKhB1DP%$+lUBJdzRm>Zq`gj^oAw;zQc8h*-%M_33"
    "BSz9CO-~64Oy~8mP_RH<XpC^!YV-b^?7tkQQTvr?w%%;y{W<T?zvum#ZJKmQQFmM7fZ}Z)C22o+??Xl5"
    "ju5G-^Q@gWb0)<>X+6*();?}zQ?OKtHQ2fTp%c5lEo7OHbp@TD8#vCwp4Qb&0;9T~qD5|222j>J^%B4l"
    "C@zCub9}Azg;@=G+p#?NjPCzzS<uuJ@0YyCG;AxRyP)_JJ#Q)}`{}0tp{MLi&S`qRt|UC`Z0!~pt5q=5"
    "MiLx?7A?Ixf&8#3_4zqPVBEAYQRPY8nOY!i7&8@H23_j&Xq|Fza_qp=1LR9FJSop`3=%j|lD=5L*wav+"
    "yMK5i={!;FF36pycLB&>EJ8q{By2dwEGkV1Bet!j?5iaII>~=cJ8NBPbUq~fHVo%9Tm(;n7}iVQs7^fl"
    "hN4X{S?yZ~>`?d)4Y2k1sOcD_o@kiz_TeJ|Rlx4SK}>ZM`~bwb#Q>#j$V6=ZCzpP13VS^Q`&wZ3(@*RD"
    "qOBhBot>bgu0TNe;HZJ2+-a>;nul|?xgw+AjyUM0TjPh+y}ktcZ2XgB1oV6xFv;l0fTWf<bd?_u=|GuR"
    "JOzEH?iO`TtPW?7o14aGrkv`?Bq<&ZUpWUP#)a<MMxzr?Dqx7qg=SBRkOZ>O`gqP$N_3Wj(8uJRB;HA|"
    "d-}hvD(sja_L|jB-?wa~w`h=u35=IQ4%%k5*DN*??%aZr_T!o@NU)j0fcWcpsJ6V?^lr+04BEF#a<aEG"
    "-w`zc1>F{H0rb4xEBZoVK%C%>lG6sL#bg3bve*g%Neo@h0k7OYMwxTn+XM<?dtsV();6&1A&ZDNgzd&Q"
    "8$W;QnKS52`)RpTKUb&P@5sISxq6k`ocr@L^{4Nq+@YVhL$#H;V?T4paxdgg{Vbg-FU$S;x%!i8%-#7}"
    "yVKX0`}H&R>k&FB!`Btc@{89g{4R5bO($1^!f)?h=-pQY;wa|RO;ts2p-djK&ogBDZ0^v{)S;t=bMJnp"
    "-X))RxikOM&isG>@Bag$_f%*"
)


if __name__ == "__main__":
    # Only checked when run as a script, tests.py loads ENUM_DATA using python 3.7
    if sys.version_info < (3, 9):
        sys.exit("Qt_convert_enum.py requires python 3.9 or newer.")

    args = parse_args()

    # The output can include any text in the code, but on windows the encoding of
    # redirected output may not support it
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    # Merge the quiet and verbosity arguments
    args.verbosity -= args.quiet

    if args.show == "dups":
        # Show duplicate enum short names found in PySide6
        checker = DuplicateEnums()
        dups = checker.enums_for_qt_py()
        qt = checker.Qt
        dups["BINDING_INFO"] = f"{qt.__binding__}=={qt.__binding_version__}"
        print(json.dumps(dups, indent=4, sort_keys=True))
        sys.exit()

    if args.infer and astroid is None:
        sys.exit("astroid must be installed to use --infer: pip install Qt.py[convert]")

    mapper = QtEnumConverter(
        verbosity=args.verbosity,
        ignored=args.ignored,
        infer=args.infer,
        code_only=args.code_only,
    )
    if args.generate:
        if args.generate_module:
            mapper.enums_for_module_path(args.generate_module, args.generate_qt6_module)
        else:
            mapper.enums_for_qt_py()
        args.generate.parent.mkdir(parents=True, exist_ok=True)
        with args.generate.open("w", encoding="utf-8", newline="\n") as f:
            json.dump(mapper.enum_data(), f, indent=1, sort_keys=True)
            f.write("\n")
        print(f"Saved enums to: {args.generate}")
        if mapper.modules_not_loaded:
            # The enums of these modules are missing, don't let them get baked
            sys.exit(f"Modules not loaded: {sorted(mapper.modules_not_loaded)}")
    elif args.bake:
        bake(args.bake)
    elif args.show:
        # Show the baked conversion information
        mapper.load_enums()
        mapper.load_enum_files(args.enums)
        if args.show == "map":
            mappings = mapper.enum_map
        else:
            mappings = mapper.enum_module  # type: ignore[assignment]
        mappings["BINDING_INFO"] = mapper.binding_info  # type: ignore[assignment]
        # These are reported instead of being converted to the mapped name. The
        # value is the suggested replacement if there is one.
        mappings["NO_QT6_EQUIVALENT"] = {  # type: ignore[assignment]
            name: mapper.suggestion(name) for name in mapper.no_qt6
        }
        print(json.dumps(mappings, indent=4, sort_keys=True))
    else:
        # Search .py files and update to fully qualified enum names
        mapper.load_enums()
        mapper.load_enum_files(args.enums)
        changes = mapper.convert_all(
            args.target, dry_run=not args.write, partial=args.partial
        )

        # Report the number of enum changes
        if args.partial:
            print(f"{changes} partial enums found.")
        elif args.write:
            print(f"{changes} enums changed.")
        else:
            print(f"{changes} enums require changes.")
        if mapper.manual_fixes:
            print(
                f"{mapper.manual_fixes} enums have no Qt6 equivalent and need to be "
                "fixed manually."
            )
        if mapper.import_fixes:
            print(f"{mapper.import_fixes} enums need an import, fix them manually.")
        if mapper.pyqt6_warnings:
            print(
                f"{mapper.pyqt6_warnings} converted enums don't exist in PyQt6, these "
                "need to be fixed manually to support it."
            )
        if mapper.failed:
            print(f"{len(mapper.failed)} files failed and may still have short enums.")
        # Files that failed may still have short enums
        if mapper.failed and (args.check or args.write):
            sys.exit(1)
        if args.check and (changes or mapper.manual_fixes or mapper.import_fixes):
            sys.exit(1)
