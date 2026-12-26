# ###################################################################################
#
# Copyright 2025 Ben Deda
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# ###################################################################################
"""Run Storyboard Studio on its own: ``python -m deda.plugins.storyboard [cut.json]``."""
from __future__ import annotations

import sys

from PySide6 import QtWidgets

from ._tool_window import StoryboardWindow


def main(argv: list[str]) -> int:
    """Open the window, with a cut if one is given, and run until it closes.

    Args:
        argv: Command line arguments without the program name.

    Returns:
        The exit code.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(argv)
    window = StoryboardWindow()
    window.show()
    if argv:
        window.open_cut(argv[0])
    return app.exec()


if __name__ == '__main__':  # pragma: no cover - only runs as a script; main() is tested
    sys.exit(main(sys.argv[1:]))
