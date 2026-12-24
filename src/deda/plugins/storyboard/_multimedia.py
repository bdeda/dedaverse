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
"""Loading QtMultimedia, which can be missing even where the rest of PySide6 works.

On Linux it needs system libraries (``libva-drm``, ``libpulse``) that a minimal installation does not have. The tool then works
without sound, so this is loaded when it is first needed and never at import time.
"""
from __future__ import annotations

import logging
from types import ModuleType

__all__ = ['audio_format', 'load_multimedia']

log = logging.getLogger(__name__)


def audio_format(multimedia: ModuleType, sample_rate: int, channels: int):
    """Return a 16-bit ``QAudioFormat``.

    Args:
        multimedia: The module from :func:`load_multimedia`.
        sample_rate: Samples per second.
        channels: Number of channels.
    """
    wanted = multimedia.QAudioFormat()
    wanted.setSampleRate(sample_rate)
    wanted.setChannelCount(channels)
    wanted.setSampleFormat(multimedia.QAudioFormat.SampleFormat.Int16)
    return wanted


def load_multimedia() -> ModuleType | None:
    """Return the ``PySide6.QtMultimedia`` module, or ``None`` if it cannot be loaded here."""
    try:
        from PySide6 import QtMultimedia  # pylint: disable=import-outside-toplevel
    except ImportError as err:
        log.warning(f'No sound: QtMultimedia cannot be loaded: {err}')
        return None
    return QtMultimedia
