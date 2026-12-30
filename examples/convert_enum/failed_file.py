# -*- coding: not-a-real-encoding -*-
"""Files that can't be checked are reported and make `--check` fail.

Python can't read this file because the encoding on the first line doesn't exist,
so the enum below is not found or converted. The same is reported for files that
can't be parsed when using `--code-only` or `--infer`. Run this from the root of
the repo, the return code is 1 even though no enums were found:
    python src/Qt_convert_enum.py examples/convert_enum/failed_file.py --check
"""

from Qt import QtWidgets

shape = QtWidgets.QFrame.Box
