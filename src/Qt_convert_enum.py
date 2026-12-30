"""Tool to convert short form Qt enums to fully qualified enums in python code.

Qt6 bindings require fully qualified enums like `QFrame.Shape.Box` instead of
the short form `QFrame.Box`. This script scans a directory of .py files and
converts any uses of the short form into the fully qualified enum. PySide2 and
PySide6 must be importable. Requires python 3.9 or newer.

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

Only enums accessed from a Qt class name like `QFrame.Box` are converted. Add
`--partial` to report other possible uses like `self.Box` that need fixing.

Use `--show map` to print every short enum and the fully qualified enum it is
converted to.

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
in PyQt5 or PyQt6. For example PyQt doesn't have `Qt.WA_DropSiteRegistered` or its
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
`membership-enums` generates `.members/enums.json`. Run it on Windows, other
platforms don't have enums like `QSettings.Registry32Format`. Then update
ENUM_DATA with:
    python3 Qt_convert_enum.py --bake .members/enums.json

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
from pathlib import Path
from typing import Optional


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

    def __init__(self, verbosity=0, ignored: str = DEFAULT_IGNORED):
        self.ignored = ignored.split(",")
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
        # Just the enum value names like "Box"
        self.enum_names: set[str] = set()
        # Short enum names that don't have a Qt6 equivalent. These are reported
        # instead of being converted to the name in enum_map. The value is the
        # full name of the enum Qt6 moved it to, or an empty string:
        # {"QPrinter.A4": "QPageSize.PageSizeId.A4", "Qt.WA_MacNoShadow": ""}
        self.no_qt6: dict[str, str] = {}
        # The number of uses of no_qt6 enums found when converting files
        self.manual_fixes = 0
        # Files that were not fully checked or saved because of an error
        self.failed: set[Path] = set()

    def enums_for_class(self, cls):
        """Include enums for a specific class."""
        # "PySide2.QtWidgets" -> "QtWidgets"
        module_name = cls.__module__.split(".")[-1]
        qt6_module = getattr(self.qt6, module_name, None)
        qt6_cls = getattr(qt6_module, cls.__name__, None)
        if qt6_cls is None:
            qt6_cls = self.moved_class(cls.__name__)

        for name in dir(cls):
            obj = getattr(cls, name)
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
        if moved is None:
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
        self.enum_names.add(name)

    def enums_for_module(self, module):
        """Include enums for all classes in this module."""
        for cls_name in dir(module):
            cls = getattr(module, cls_name)
            if isinstance(cls, type):
                self.enums_for_class(cls)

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

    def enum_data(self) -> dict:
        """Returns the enums as {module: {class: {enum: [names]}}}.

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
        if not self.enum_map:
            self.enums_for_qt_py()

        # Read the content
        content, encoding = self.read_file(filepath, root)
        if content is None:
            return 0

        relative_path = filepath.relative_to(root)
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

            if k in self.no_qt6:
                # Conversions don't add or remove lines so these line numbers
                # match the original file
                for match in p.finditer(content):
                    lineno = content.count("\n", 0, match.start()) + 1
                    self.report_no_qt6(relative_path, lineno, k)
                continue

            # Substitute all occurrences of k (key) in 'content' with v (value). The
            # 'subn()' method returns a tuple (new_string, number_of_subs_made).
            new_content, n = p.subn(v, content)
            if n == 0:
                assert new_content == content
                continue
            assert new_content != content
            q = "'"
            print(f"{q}{relative_path}{q}: Replace {q}{k}{q} => {q}{v}{q} ({n})")
            content = new_content
            # Record the number of enums updated in this file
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

    def report_no_qt6(self, relative_path: Path, lineno: int, short_name: str):
        """Report code using an enum that doesn't have a Qt6 equivalent."""
        self.manual_fixes += 1
        q = "'"
        msg = f"{q}{short_name}{q} has no Qt6 equivalent, fix manually"
        suggestion = self.suggestion(short_name)
        if suggestion:
            msg = f"{msg}: use {suggestion}"
        print(f"{q}{relative_path}{q}:{lineno}: {msg}")

    def find_partials(self, filepath: Path, root: Path) -> int:
        """Find and report potential partial Enum uses

        We can't automatically replace them as this has a high likelihood of
        false positives.
        """
        if not self.enum_map:
            self.enums_for_qt_py()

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
        for ln, line in enumerate(content.split("\n")):
            # Removing the full names below is slow, skip lines that can't match
            if not self.partial_enum.search(line):
                continue
            clean_line = line.rstrip()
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
        "--write.",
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
        "names. dups requires PySide6 and the others also require PySide2 installed.",
    )
    mapping.add_argument(
        "--generate",
        type=Path,
        metavar="PATH",
        help="Generate the enum mapping and save it as json to PATH. Requires "
        f"{QtEnumConverter.QT5_BINDING} and {QtEnumConverter.QT6_BINDING} installed.",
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


def add_binding_info(data, qt, modules_not_loaded=None):
    """Adds info on the PySide version used to generate this dict.

    Uses the name BINDING_INFO, etc as this normally gets sorted to the top of
    the json output when using `sort_keys`.
    """
    data["BINDING_INFO"] = f"{qt.__binding__}=={qt.__binding_version__}"
    # Add lists of modules that could not be imported
    if modules_not_loaded:
        data["MODULES_NOT_LOADED"] = sorted(modules_not_loaded)


def encode_enum_data(data: dict) -> str:
    """Compress the json data from `--generate` into the ENUM_DATA format."""
    text = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return base64.b85encode(zlib.compress(text.encode("utf-8"), 9)).decode("ascii")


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
    # Placeholder for an empty mapping, replaced by running `--bake`
    "c-pJ31ponc0Qm"
)


if __name__ == "__main__":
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
        add_binding_info(dups, checker.Qt)
        print(json.dumps(dups, indent=4, sort_keys=True))
        sys.exit()

    mapper = QtEnumConverter(verbosity=args.verbosity, ignored=args.ignored)
    if args.generate:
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
        # Show the conversion information gathered from PySide2 and PySide6
        mapper.enums_for_qt_py()
        if args.show == "map":
            mappings = mapper.enum_map
        else:
            mappings = mapper.enum_module  # type: ignore[assignment]
        add_binding_info(mappings, mapper.qt5, mapper.modules_not_loaded)
        # These are reported instead of being converted to the mapped name. The
        # value is the suggested replacement if there is one.
        mappings["NO_QT6_EQUIVALENT"] = {  # type: ignore[assignment]
            name: mapper.suggestion(name) for name in mapper.no_qt6
        }
        print(json.dumps(mappings, indent=4, sort_keys=True))
    else:
        # Search .py files and update to fully qualified enum names
        mapper.enums_for_qt_py()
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
        if mapper.failed:
            print(f"{len(mapper.failed)} files failed and may still have short enums.")
        # Files that failed may still have short enums
        if mapper.failed and (args.check or args.write):
            sys.exit(1)
        if args.check and (changes or mapper.manual_fixes):
            sys.exit(1)
