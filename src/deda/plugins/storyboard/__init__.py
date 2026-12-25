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

This package currently holds the Qt-free core (phase 1 of ``docs/storyboard_tool/PLAN.md``): the cut data
model, frame and edit math, script parsing and cut storage. The window, agents, blockout and generation
arrive in later phases; until then this package registers no plugin.
"""
from ._model import *  # noqa: F401,F403
from ._model import __all__ as _model_all
from ._script import *  # noqa: F401,F403
from ._script import __all__ as _script_all
from ._store import *  # noqa: F401,F403
from ._store import __all__ as _store_all
from ._timeline import *  # noqa: F401,F403
from ._timeline import __all__ as _timeline_all

__version__ = '0.1.0'
__vendor__ = 'Deda'

__all__ = sorted({*_model_all, *_script_all, *_store_all, *_timeline_all})
