## `convert_enum` example

These files show what [`Qt_convert_enum.py`](/src/Qt_convert_enum.py) can and can't convert. It replaces short Qt5 enums like `Qt.AlignLeft` with the fully qualified names Qt6 uses, like `Qt.AlignmentFlag.AlignLeft`. See [Fully Qualified Enums](/CAVEATS.md#fully-qualified-enums) for why this is needed.

| File | Shows
|:-----|:-----
| [`example.py`](example.py) | Most of the supported features, start here
| [`add_class_import.py`](add_class_import.py) | `--infer` adding a missing `from Qt.QtWidgets import QFrame` import
| [`add_module_import.py`](add_module_import.py) | `--infer` adding a missing `from Qt import QtWidgets` import
| [`custom_enums.py`](custom_enums.py) | Converting enums of a module that isn't in Qt.py, using `--enums` with [`qsci.json`](qsci.json)
| [`failed_file.py`](failed_file.py) | A file that can't be read, so it's reported and makes `--check` fail
| [`limitations.py`](limitations.py) | Enums that are missed or incorrectly converted
| [`unknown_import.py`](unknown_import.py) | `--infer` reporting an enum because it's not clear what to import
| [`main.py`](main.py) | Tests that the converted examples work, run by tox for each Qt binding

<br>

#### Usage

Run these from the root of the repo. The files are only modified if you add `--write`. This requires python 3.9 or newer, but no Qt binding.

```bash
# Show the enums that would be converted
$ python src/Qt_convert_enum.py examples/convert_enum

# Skip comments and strings
$ python src/Qt_convert_enum.py examples/convert_enum --code-only

# List possible enums that can't be converted automatically
$ python src/Qt_convert_enum.py examples/convert_enum --code-only --partial -v

# Return 1 if any enums or files need to be fixed
$ python src/Qt_convert_enum.py examples/convert_enum --check
```

`--infer` also converts enums accessed from instances and subclasses, like `self.Box`. It requires [astroid](https://pypi.org/project/astroid/).

```bash
$ pip install .[convert]
$ python src/Qt_convert_enum.py examples/convert_enum --code-only --infer --enums examples/convert_enum/qsci.json
```

<br>

#### Output

These are the main messages:

```bash
# Converted when using --write
'example.py': Replace 'Qt.AlignLeft' => 'Qt.AlignmentFlag.AlignLeft' (1)

# Not converted, you need to fix this manually. Shows what to use instead if known
'example.py':45: 'QPrinter.A4' has no Qt6 equivalent, fix manually: use QPageSize(QPageSize.PageSizeId.A4)

# Not converted, --infer doesn't know what to import. Add the import, then run it again
'unknown_import.py':17: 'self.Box' => 'QFrame.Shape.Box' needs an import, fix manually

# Converted, but the new name doesn't exist in PyQt6
'example.py':58: Warning: 'Qt.DockWidgetArea.DockWidgetArea_Mask' doesn't exist in PyQt6: use AllDockWidgetAreas

# Not checked, this file may still have short enums
Failed to read failed_file.py: unknown encoding: not-a-real-encoding
```

<br>

#### Converting the examples

`--write` doesn't create backups, so convert a copy of this folder and compare it to the original.

```bash
$ cp -r examples/convert_enum converted
$ python src/Qt_convert_enum.py converted --code-only --infer --enums converted/qsci.json --write
$ git diff --no-index examples/convert_enum converted
```

The `QLabel.Box` change in `limitations.py` is deliberately wrong. Classes are only checked by name, so review the changes made to your own code before committing them.
