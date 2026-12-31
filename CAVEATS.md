## Caveats

There are cases where Qt.py is not handling incompatibility issues.

- [QtCore.QAbstractItemModel.createIndex](#qtcoreqabstractmodelcreateindex)
- [QtCore.QItemSelection](#qtcoreqitemselection)
- [QtCore.Slot](#qtcoreslot)
- [QtWidgets.QAction.triggered](#qtwidgetsqactiontriggered)
- [QtWidgets.qApp](#qtwidgetsqapp)
- [QtWidgets.QFontDialog.getFont](#qtwidgetsqfontdialoggetfont)
- [Fully Qualified Enums](#fully-qualified-enums)


<br>


**Tests**

Code blocks in this document are automatically tested at each commit before being accepted into the project. In order for your code to run successfully, follow these guidelines.

1. Each caveat MUST contain (1) a header, (2) description, (3) one or more examples and (4, optional) a solution.
1. Each caveat MUST have a header prefixed with four hashtags, e.g. `#### My Heading`.
1. Each example MAY target more than one binding at once by listing them comma-separated on the first line, e.g. `# PySide2, PyQt5`; the same example is then run once per listed binding. This is encouraged whenever the example applies identically to more than one binding.
1. Each example MUST visualise return value and any exceptions thrown.
1. An example MUST reside under a heading, e.g. `#### My Heading`
1. The first line of each example MUST be `# MyBinding`, where `MyBinding` is the binding you intend to test with, such as `PySide6` or `PyQt6`.
1. Examples MUST be in [doctest](https://docs.python.org/3.13/library/doctest.html) format. See other caveats for samples.
1. Examples MUST `import Qt` (where appropriate), NOT e.g. `import PyQt5`.
1. Examples MAY include `untested` in which case the continuous integration mechanism will look the other way, e.g. `# PyQt6, untested`
1. Examples MAY include `qapp` in which case a `QApplication` is created (reusing one if it already exists) before the example runs, e.g. `# PyQt5, qapp`. Note `QApplication.exit()` does not destroy the singleton, so a `QApplication` created by any test (tagged `qapp` or not) persists for the rest of the process; any example that creates its own must reuse an existing instance (`QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)`) rather than assuming none exists yet.
1. Examples MAY include `hide_dialogs` to prevent any `QDialog` they open from showing on screen while testing, e.g. `# PyQt5, hide_dialogs`. This also does everything `qapp` does. The example is still responsible for closing the dialog, and native dialogs can not be hidden.
1. Ellipsis (...) can be used as a wildcard for return text checking, e.g. `AttributeError: type ...`.


<br>


#### QtGui.QAbstractItemModel.createIndex

In PySide2/6, if the last argument (the id) a Overflow error is raised. While in PyQt5/6 it gets coerced into an undefined unsigned value.

```python
# PySide2, PySide6
>>> from Qt import QtGui
>>> model = QtGui.QStandardItemModel()
>>> index = model.createIndex(0, 0, -1)
Traceback (most recent call last):
...
OverflowError: can't convert negative int to unsigned
```

```python
# PyQt5, PyQt6
>>> from Qt import QtGui
>>> model = QtGui.QStandardItemModel()
>>> index = model.createIndex(0, 0, -1)
>>> int(index.internalId()) == 18446744073709551615
True
```

##### Usecase

I had been using the id as an index into a list. But the unexpected return value from PyQt4 broke it by being invalid. The workaround was to always check that the returned id was between 0 and the max size I expect.  

\- @justinfx


<br>


#### QtCore.QItemSelection

PySide2/6 has the `QItemSelection.isEmpty` and `QItemSelection.empty` attributes while PyQt5/6 only has the `QItemSelection.isEmpty` attribute.

```python
# PySide2, PySide6
>>> from Qt import QtCore
>>> func = QtCore.QItemSelection.isEmpty
>>> func = QtCore.QItemSelection.empty
```

```python
# PyQt5, PyQt6
>>> from Qt import QtCore
>>> func = QtCore.QItemSelection.isEmpty
>>> func = QtCore.QItemSelection.empty
Traceback (most recent call last):
...
AttributeError: type object 'QItemSelection' has no attribute 'empty'...
```

##### Workaround

They both support the `len(selection)` operation.

```python
# PySide2, PySide6, PyQt5, PyQt6
>>> from Qt import QtCore
>>> selection = QtCore.QItemSelection()
>>> len(selection)
0
```


<br>


#### QtCore.Slot

PySide2/6 allows for a `result=None` keyword param to set the return type. PyQt5/6 crashes:

```python
# PySide2, PySide6
>>> from Qt import QtCore, QtWidgets
>>> slot = QtCore.Slot(QtWidgets.QWidget, result=None)
```

```python
# PyQt5, PyQt6
>>> from Qt import QtCore, QtWidgets
>>> slot = QtCore.Slot(QtWidgets.QWidget)
>>> slot = QtCore.Slot(QtWidgets.QWidget, result=None)
Traceback (most recent call last):
...
TypeError: bytes or ASCII string expected not 'NoneType'
```


<br>


#### QtWidgets.QAction.triggered

PySide2/6 cannot accept any arguments. In PyQt5/6, `QAction.triggered` signal can be passed arguments and doesn't return anything.

```python
# PySide2, PySide6, qapp
>>> from Qt import QtCore, QtWidgets
>>> obj = QtCore.QObject()
>>> action = QtWidgets.QAction(obj)
>>> action.triggered.emit()  # Note the return value (!)
True
>>> action.triggered.emit(True)
Traceback (most recent call last):
...
TypeError: triggered() only accepts 0 argument(s), 1 given!
```

```python
# PyQt5, PyQt6, qapp
>>> from Qt import QtCore, QtWidgets
>>> obj = QtCore.QObject()
>>> action = QtWidgets.QAction(obj)
>>> action.triggered.emit()
>>> action.triggered.emit(True)
```


<br>


#### QtWidgets.qApp

`qApp` is not included in Qt.py due to the way Qt keeps this up to date with the currently active QApplication.

Qt implicitly updates this variable through monkey patching whenever a new QApplication is instantiated. This means that our variable quickly goes out of date and is not updated at the same time.

```python
# PySide2, PySide6, PyQt5, PyQt6
>>> from Qt import QtWidgets
>>> "qApp" in dir(QtWidgets)
False
```

##### Workaround

Use `QApplication.instance()` instead.

Technically, there is no difference between the two, apart from more characters to type.

```python
# PySide2, PySide6, PyQt5, PyQt6, untested
>>> from Qt import QtWidgets
>>> app = QtWidgets.QApplication(sys.argv)
>>> app == QtWidgets.QApplication.instance()
True
```

Note: this workaround is marked untested to prevent issues with the `qapp` marker. This test explicitly shows the creation of the instance instead of using `QApplication.instance()`.


<br>


#### QtWidgets.QFontDialog.getFont

PySide2/6 returns `(ok, font)` while PyQt5/6 returns `(font, ok)`.

**Note**: The `options` argument and the `QTimer` are only used so these examples can be tested without user interaction, you don't need them to use `getFont`. `DontUseNativeDialog` forces Qt to use its own dialog instead of the one provided by the operating system (e.g. on macOS). A native dialog is not a `QWidget`, so `activeModalWidget` can't be used to close it.

```python
# PySide2, PySide6, hide_dialogs
>>> from Qt import QtCore, QtGui, QtWidgets
>>> options = QtWidgets.QFontDialog.FontDialogOption.DontUseNativeDialog
>>> # Cancel the dialog as soon as it opens
>>> QtCore.QTimer.singleShot(0, lambda: QtWidgets.QApplication.activeModalWidget().reject())
>>> result = QtWidgets.QFontDialog.getFont(QtGui.QFont(), None, "Select Font", options)
>>> [type(value).__name__ for value in result]
['bool', 'QFont']
```

```python
# PyQt5, PyQt6, hide_dialogs
>>> from Qt import QtCore, QtGui, QtWidgets
>>> options = QtWidgets.QFontDialog.FontDialogOption.DontUseNativeDialog
>>> # Cancel the dialog as soon as it opens
>>> QtCore.QTimer.singleShot(0, lambda: QtWidgets.QApplication.activeModalWidget().reject())
>>> result = QtWidgets.QFontDialog.getFont(QtGui.QFont(), None, "Select Font", options)
>>> [type(value).__name__ for value in result]
['QFont', 'bool']
```

##### Workaround

Use the compatibility wrapper, it returns `(ok, font)` for all bindings. It accepts the same arguments as `QFontDialog.getFont`.

```python
# PySide2, PySide6, PyQt5, PyQt6, hide_dialogs
>>> from Qt import QtCompat, QtCore, QtGui, QtWidgets
>>> options = QtWidgets.QFontDialog.FontDialogOption.DontUseNativeDialog
>>> # Cancel the dialog as soon as it opens
>>> QtCore.QTimer.singleShot(0, lambda: QtWidgets.QApplication.activeModalWidget().reject())
>>> result = QtCompat.getFont(QtGui.QFont(), None, "Select Font", options)
>>> [type(value).__name__ for value in result]
['bool', 'QFont']
```


<br>


#### Fully Qualified Enums

In Qt6 both PySide6 and PyQt6 are moving from custom Enum classes to python Enums.
This means you should be moving from short form Enums `QFont.Bold` to
fully qualified Enum names `QFont.Weight.Bold`.

PySide6 currently has a [forgiveness mode](https://doc.qt.io/qtforpython-6/considerations.html#doing-a-smooth-transition-from-the-old-enums) where you can still use `QFont.Bold`
on a Qt class object but no longer let you use `QFont().Bold` on a instance of the
class. PyQt6 doesn't let you use either of these options and you must use the fully
qualified Enum name `QFont.Weight.Bold`.

There have already been a few short enum name conflicts introduced. `QtGui.QColorSpace`
for example has the enums `QColorSpace.NamedColorSpace.AdobeRgb` with a value of
3 and `QColorSpace.Primaries.AdobeRgb` with a value of 2. The value doesn't match
so you may not be passing the value you expect when using short enums. You can use
the `--show dups` mode of [Qt_convert_enum.py](src/Qt_convert_enum.py) to generate a listing of duplicates
currently found in PySide6.

PySide, PyQt4 and older releases of PySide2 and PyQt5 can only use short enums
and are not compatible with fully qualified enum names. If you need to support Qt4
and Qt5 then use short enum's. You should also limit to `Qt.py<2`. Unfortunately
your code won't easily work with PyQt6.

For maximum compatibility with Qt5 and Qt6 moving forward, you should always use
the fully qualified enum name. Even if you only plan to support PySide2/6 you are
encouraged to use the fully qualified names for future proofing.

To convert existing code from short to fully qualified enum names use the
[Qt_convert_enum.py](src/Qt_convert_enum.py) script included with Qt.py. It requires
python 3.9 or newer, but this can be a different python than your code uses.

```bash
$ pip3 install Qt.py
$ python3 .../Qt_convert_enum.py /path/to/code/directory/to/update
```
No Qt binding is required, the enum mapping is generated from PySide2 and
PySide6 and included in the script. Short enums removed from Qt6 like
`Qt.MidButton` are converted to the alias Qt6 still has,
`Qt.MouseButton.MiddleButton`.

Short enums without a Qt6 equivalent like `Qt.WA_MacNoShadow` or `QPrinter.A4` are
not converted. They are reported with their line number so you can fix them manually:

```
'example.py':5: 'Qt.WA_MacNoShadow' has no Qt6 equivalent, fix manually
'example.py':8: 'QPrinter.A4' has no Qt6 equivalent, fix manually: use QPageSize(QPageSize.PageSizeId.A4)
```

If Qt6 moved the enum the report suggests what to use instead. These aren't
converted automatically because the code using the enum may also need to change.

These make `--check` fail. If the code only runs in Qt5, use
the fully qualified name `Qt.WidgetAttribute.WA_MacNoShadow` so it's not reported.

A few enums work in PyQt5 and PySide6 but don't exist in PyQt6. These are converted
and show a warning, you only need to fix them if your code supports PyQt6:

```
'example.py':9: Warning: 'Qt.DockWidgetArea.DockWidgetArea_Mask' doesn't exist in PyQt6: use AllDockWidgetAreas
```

The warning is only shown when the enum is converted. Code already using the fully
qualified name is not checked, and the warnings don't make `--check` fail.

This will search every .py file in the directory recursively and list any short
enums that need replaced in each file. You can also pass a single file. Files that
can't be read using their encoding are reported and not changed.

To actually update the code add `--write` flag. This updates existing files and
does not make backups of the existing files, so make sure to do that first. The
return code is 1 if any files could not be read, parsed or saved.

To check for enum use regression you can add `--check`. The return code is 1 if any
enums require changing, or if any files could not be read or parsed. A return code of
zero indicates that no enum changes are required. This check can only find and fix
code that is directly using enums on Qt class names. If you used `self.EnumName` or other
methods of accessing the enum objects the `--partial` check may find them. This is
unable to automatically fix your code, so it can't be used with `--write`, but shows
you possible code that you will need to manually fix.

Enums in comments and strings are also converted. Add `--code-only` to skip them.
f-strings are not skipped because they can contain code.

To automatically fix many of those cases add `--infer`. This uses [astroid](https://pypi.org/project/astroid/)
(`pip3 install Qt.py[convert]`) to infer the class of objects like `self` and converts
`self.Box` inside a `QFrame` subclass to `QFrame.Shape.Box`, adding any imports
the change requires. If it's not clear what to import, for example if the file only
imports PySide6, the enum is reported and makes `--check` fail but is not
converted. astroid doesn't use type annotations and can't inspect
compiled modules, so objects like annotated function arguments are still left
for `--partial`.

##### Enums from other Qt modules

Enums from Qt modules that aren't part of Qt.py, like QScintilla or your own
compiled Qt modules, can also be converted. Generate their enum mapping with that
module installed, then pass it to any check or conversion with `--enums`. It can
be used more than once. For example this QScintilla code:

```py
from PyQt5.Qsci import QsciScintilla


class Editor(QsciScintilla):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEolMode(self.EolUnix)
        self.setFolding(QsciScintilla.BoxedTreeFoldStyle)
```

```bash
$ python3.11 -m pip install Qt.py[convert] QScintilla==2.14.1 PyQt6-QScintilla==2.14.1
$ python3.11 -m Qt_convert_enum --generate qsci.json --generate-module PyQt5.Qsci --generate-qt6-module PyQt6.Qsci
Saved enums to: qsci.json
$ python3.11 -m Qt_convert_enum /path/to/code --infer --write --enums qsci.json
'editor.py': Replace 'QsciScintilla.BoxedTreeFoldStyle' => 'QsciScintilla.FoldStyle.BoxedTreeFoldStyle' (1)
'editor.py':7: Replace 'self.EolUnix' => 'QsciScintilla.EolMode.EolUnix'
2 enums changed.
```

```py
        self.setEolMode(QsciScintilla.EolMode.EolUnix)
        self.setFolding(QsciScintilla.FoldStyle.BoxedTreeFoldStyle)
```

Use the import path your code uses for `--generate-module`, `--infer` uses it to add any
imports the change requires. If your code already uses `from PyQt5 import Qsci` or
`import PyQt6.Qsci`, that is used instead of adding an import. `--generate-qt6-module` is optional, it converts short enums
removed in Qt6 to their Qt6 name and reports the ones without a Qt6 equivalent.
Modules only built for Qt6 don't have short
enums, their Qt5 short names are generated from each enum's members.
