"""--infer adds an import if the class or module it needs isn't imported.

This file imports modules using `from Qt import ...`, so `--infer` adds the
QtWidgets module. See add_class_import.py for the other import style and
example.py for how to use it.
"""

import Qt
from Qt import QtCore


class Frame(Qt.QtWidgets.QFrame):
    def setup(self):
        # QtWidgets isn't imported, this needs `from Qt import QtWidgets`
        self.setFrameShape(self.Box)
        # QtCore is already imported
        self.setFocusPolicy(QtCore.Qt.NoFocus)
