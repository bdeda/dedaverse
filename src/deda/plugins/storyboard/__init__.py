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
"""Storyboard Studio core: script to storyboard to blockout to final video, on one timeline.

The core modules (``_model``, ``_timeline``, ``_timeline_edit``, ``_audio``, ``_script``, ``_store``, ``_sketch``,
``_revisions``, ``_new_cut``) do not use Qt. The window (``_tool_window``) is imported only when the tool is launched.
It starts a cut from a script, plays and edits it with scratch sound, lets you sketch over its plates in layers,
publishes the result as a new plate version and shows which blockouts and takes that leaves out of date. Agents,
blockout and generation arrive in later phases of ``docs/storyboard_tool/PLAN.md``.

To launch it from Dedaverse, add a service named ``storyboard`` to the project and double-click it. To launch it on
its own, run ``python -m deda.plugins.storyboard [cut.json]``.
"""
import logging

from deda.core import PluginRegistry, Tool

from ._audio import *  # noqa: F401,F403
from ._audio import __all__ as _audio_all
from ._model import *  # noqa: F401,F403
from ._model import __all__ as _model_all
from ._new_cut import *  # noqa: F401,F403
from ._new_cut import __all__ as _new_cut_all
from ._revisions import *  # noqa: F401,F403
from ._revisions import __all__ as _revisions_all
from ._script import *  # noqa: F401,F403
from ._script import __all__ as _script_all
from ._sketch import *  # noqa: F401,F403
from ._sketch import __all__ as _sketch_all
from ._store import *  # noqa: F401,F403
from ._store import __all__ as _store_all
from ._timeline import *  # noqa: F401,F403
from ._timeline import __all__ as _timeline_all
from ._timeline_edit import *  # noqa: F401,F403
from ._timeline_edit import __all__ as _timeline_edit_all

__version__ = '0.4.0'
__vendor__ = 'Deda'

__all__ = sorted({'StoryboardTool', *_audio_all, *_model_all, *_new_cut_all, *_revisions_all, *_script_all,
                  *_sketch_all, *_store_all, *_timeline_all, *_timeline_edit_all})

log = logging.getLogger(__name__)


class StoryboardTool(Tool):
    """The Storyboard Studio window."""

    def __init__(self) -> None:
        super().__init__(name='storyboard', version=__version__,
                         description='Play, edit and sketch over a storyboard cut')

    def initialize_window(self, parent):
        """Build the window (once) and return it."""
        from ._tool_window import StoryboardWindow  # pylint: disable=import-outside-toplevel
        if self._window_instance is None:
            self._window_instance = StoryboardWindow(parent=parent)
        return self._window_instance

    def load(self) -> bool:
        """Nothing to prepare; the window is built when launched."""
        self._loaded = True
        return True


PluginRegistry().register(StoryboardTool())
