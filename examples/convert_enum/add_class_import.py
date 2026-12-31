"""--infer adds an import if the class or module it needs isn't imported.

This file imports classes using `from Qt.QtCore import ...`, so `--infer` adds the
QFrame and QTreeView classes. See add_module_import.py for the other import style
and example.py for how to use it.
"""

from typing import TYPE_CHECKING

import Qt
from Qt.QtCore import QTimer

if TYPE_CHECKING:
    # Not imported when the code is run, so --infer still adds a QTreeView import
    from Qt.QtWidgets import QTreeView


def expand(view: "QTreeView"):
    view.expandAll()


class Frame(Qt.QtWidgets.QFrame):
    def setup(self):
        # QFrame isn't imported, this needs `from Qt.QtWidgets import QFrame`
        self.setFrameShape(self.Box)
        QTimer.singleShot(0, self.show)


class Tree(Qt.QtWidgets.QTreeView):
    def setup(self):
        # Classes from the same module are added to a single import
        self.setSelectionMode(self.ExtendedSelection)
        expand(self)
