"""Short Qt5 enums showing what Qt_convert_enum.py supports.

Run these from the root of the repo. Nothing is modified without `--write`, copy
this folder before using it.

Show the enums that would be converted:
    python src/Qt_convert_enum.py examples/convert_enum
Only check a single file:
    python src/Qt_convert_enum.py examples/convert_enum/example.py
Skip comments and strings:
    python src/Qt_convert_enum.py examples/convert_enum --code-only
Also convert enums accessed from instances and subclasses, requires astroid:
    python src/Qt_convert_enum.py examples/convert_enum --code-only --infer
Also convert the QScintilla enums in custom_enums.py:
    python src/Qt_convert_enum.py examples/convert_enum --code-only --infer \
        --enums examples/convert_enum/qsci.json
List possible enums that can't be converted automatically:
    python src/Qt_convert_enum.py examples/convert_enum --code-only --partial -v

See limitations.py for enums that are not supported.
"""

from Qt import QtCore, QtGui, QtWidgets
from Qt.QtCore import QFile, QLibraryInfo, QLineF, Qt
from Qt.QtPrintSupport import QPrinter


def converted(label, event, palette):
    """Enums accessed from a Qt class are converted."""
    # More than one on a line, with or without the module name
    label.setAlignment(Qt.AlignLeft | QtCore.Qt.AlignTop)
    # Enums inherited from a base class, this is from QFrame
    label.setFrameShape(QtWidgets.QLabel.Box)
    # Aliases Qt6 removed use the Qt6 name: MiddleButton and Window
    if event.button() == Qt.MidButton:
        return palette.color(QtGui.QPalette.Background)
    # Already fully qualified, not changed
    return palette.color(QtGui.QPalette.ColorRole.Window)


def no_qt6_equivalent(widget, printer, line, other):
    """Enums Qt6 doesn't have are reported but not converted."""
    widget.setAttribute(Qt.WA_MacNoShadow)
    # Qt6 moved these, so the report suggests what to use instead
    printer.setPageSize(QPrinter.A4)
    printer.setOrientation(QPrinter.Landscape)
    QLibraryInfo.location(QLibraryInfo.PluginsPath)
    if line.intersect(other, QtCore.QPointF()) == QLineF.BoundedIntersection:
        return
    # Use the fully qualified name in Qt5 only code so it's not reported
    widget.setAttribute(Qt.WidgetAttribute.WA_MacNoShadow)


def missing_from_pyqt6(app, file):
    """These work in PySide6. They are converted with a warning about PyQt6."""
    app.setAttribute(Qt.AA_EnableHighDpiScaling)
    file.map(0, 10, QFile.NoOptions)
    return Qt.DockWidgetArea_Mask, Qt.MPenStyle


def comments_and_strings():
    """Skipped when using --code-only: Qt.AlignRight"""
    # A comment using Qt.AlignRight
    text = "A string using Qt.AlignRight"
    # f-strings can contain code so they are always converted
    return f"{text} {Qt.AlignRight}"


class Frame(QtWidgets.QFrame):
    """--infer converts enums accessed from instances and subclasses."""

    def setup(self):
        self.setFrameShape(self.Box)
        self.setFrameShadow(self.Raised)
        return f"{self.Panel}"


class SubFrame(Frame):
    # This isn't the Qt enum, so --infer doesn't change uses of it
    Plain = "plain"

    def setup(self):
        return self.HLine, self.Plain


class Printer(QPrinter):
    def setup(self):
        # --infer also reports enums without a Qt6 equivalent
        self.setPageSize(self.A4)


def instances():
    frame = SubFrame()
    return frame.VLine, SubFrame.StyledPanel


def partial(view: QtWidgets.QTreeView, get_frame):
    """Only --partial finds these, they need to be fixed manually.

    Type annotations are not used to infer the class.
    """
    view.setSelectionMode(view.ExtendedSelection)
    # Converting this would remove the function call
    return get_frame().Sunken
