"""--infer reports enums that need an import if it's not clear what to import.

This file only uses PySide6, so importing QFrame from Qt.py could break it. The enum
is not converted, but it makes `--check` fail. Run this from the root of the repo, the
return code is 1:
    python src/Qt_convert_enum.py examples/convert_enum/unknown_import.py --infer --check

To fix it import QFrame, then `--infer` can convert it:
    from PySide6.QtWidgets import QFrame
"""

import PySide6.QtWidgets


class Frame(PySide6.QtWidgets.QFrame):
    def setup(self):
        self.setFrameShape(self.Box)
