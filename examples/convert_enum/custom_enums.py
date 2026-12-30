"""Enums from modules that aren't in Qt.py are converted by using `--enums`.

This uses QScintilla, install it for the Qt binding you use. This also installs
the Qt binding:
    pip install PyQt6-QScintilla
    pip install QScintilla  # PyQt5

It isn't needed to convert this file, only to import it or to use `--generate`.
See example.py for how to convert it, `--infer` requires astroid. To install it run
this from the root of the repo:
    pip install .[convert]

The enums in qsci.json are only the ones used here. `--generate` creates this file
for a module, install both of the QScintilla packages to use
`--generate-qt6-module`:
    python src/Qt_convert_enum.py --generate qsci.json \
        --generate-module PyQt5.Qsci --generate-qt6-module PyQt6.Qsci
"""

try:
    from PyQt6 import Qsci
except ImportError:
    from PyQt5 import Qsci


class Editor(Qsci.QsciScintilla):
    def setup(self):
        self.setFolding(Qsci.QsciScintilla.BoxedTreeFoldStyle)
        # --infer uses the Qsci module imported above for either binding
        self.setEolMode(self.EolUnix)
