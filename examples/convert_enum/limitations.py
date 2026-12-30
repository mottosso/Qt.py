"""Known limitations of Qt_convert_enum.py, these need to be fixed manually.

After converting your code use `--partial` to list enums that may still need to be
fixed. It only checks the name of the enum so some of them may not be Qt enums:
    python src/Qt_convert_enum.py examples/convert_enum/limitations.py --partial -v

--infer only adds an import if it knows where the file imports Qt.py from. If a file
only imports PySide6, or uses `from studio.vendor import Qt`, enums that need a new
import are reported but not converted, see unknown_import.py.

It can't find everything, see not_found. Only .py files are checked when passing a
directory, not .pyw or .pyi files. See example.py for what is supported.
"""

from Qt import QtWidgets
from Qt.QtWidgets import QFrame as BaseFrame


class Frame(QtWidgets.QFrame):
    def found_by_partial(self):
        """These are not converted, but --partial finds them."""
        # The class was imported using a different name
        shape = BaseFrame.Box
        # The class of attributes and variables using a Qt class isn't known
        self.child = QtWidgets.QFrame()
        shape = self.child.Panel
        # Converting these would remove a function call
        shape = super().HLine
        shape = type(self).VLine
        # The class and enum are on different lines
        # fmt: off
        shape = (QtWidgets.QFrame
                 .WinPanel)
        # fmt: on
        return shape

    def not_found(self):
        """Nothing finds these, search your code for getattr."""
        shape = getattr(QtWidgets.QFrame, "Box")  # noqa: B009
        # Spaces around the "."
        shape = QtWidgets.QFrame . Panel  # fmt: skip
        return shape


def incorrectly_converted():
    """The class is only checked by name, this converts an enum that isn't Qt's."""

    class QLabel:
        Box = "Not a Qt enum"

    return QLabel.Box
