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
"""Tests for the taskbar icon and the add button."""

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

import deda.app
from deda.app import _buttons, _taskbar_icon


class Parent(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.opened = 0
        self.closed = False

    def _open_project_settings(self):
        self.opened += 1


@pytest.fixture
def ini_settings(tmp_path, monkeypatch):
    """Keep QSettings out of the registry: the icon gets an ini-file QSettings inside tmp_path."""
    real = QtCore.QSettings

    class IniSettings:
        def __new__(cls, organization, application):
            return real(str(tmp_path / f'{organization}_{application}.ini'), real.IniFormat)

    monkeypatch.setattr(_taskbar_icon.QtCore, 'QSettings', IniSettings)


class TestTaskbarIcon:
    @pytest.fixture
    def icon(self, qapp, ini_settings):
        parent = Parent()
        icon = _taskbar_icon.TaskbarIcon(QtGui.QIcon(), parent)
        yield icon
        icon.hide()

    def test_menu_structure_and_default_view_state(self, icon):
        texts = [a.text() for a in icon.contextMenu().actions()]
        assert texts == ['Project', 'View', 'Restart']
        assert all(a.isChecked() for a in (icon._action_assets, icon._action_apps,
                                           icon._action_services, icon._action_tasks))
        assert icon.toolTip() == 'Dedaverse is running.'

    def test_project_action_calls_the_parent(self, icon):
        icon.contextMenu().actions()[0].trigger()
        assert icon.parent().opened == 1

    def test_view_toggles_are_remembered(self, icon):
        icon._action_apps.setChecked(False)
        icon._action_apps.trigger()      # trigger toggles a checkable action back to checked
        icon._action_apps.setChecked(False)
        icon._on_view_toggled(_taskbar_icon._KEY_VIEW_APPS, icon._action_apps)
        assert icon._settings.value(_taskbar_icon._KEY_VIEW_APPS, True, type=bool) is False

    def test_update_action_appears_changes_and_goes_away(self, icon):
        icon.set_update_available(False)                      # nothing to remove yet
        icon.set_update_available(True, '1.2.3')
        assert icon._action_update_restart.text() == 'Update and restart (v1.2.3)'
        icon.set_update_available(True)
        assert icon._action_update_restart.text() == 'Update and restart'
        texts = [a.text() for a in icon.contextMenu().actions()]
        assert texts.index('Update and restart') < texts.index('Restart')
        icon.set_update_available(False)
        assert icon._action_update_restart is None
        assert 'Update and restart' not in [a.text() for a in icon.contextMenu().actions()]

    def test_restart_and_update_exit_with_their_codes(self, icon):
        with pytest.raises(SystemExit) as restart:
            icon._on_restart()
        with pytest.raises(SystemExit) as update:
            icon._on_update_restart()
        assert restart.value.code == deda.app.RESTART_CODE and update.value.code == deda.app.UPDATE_CODE

    def test_exit_closes_the_parent_and_quits(self, icon, monkeypatch):
        quit_calls = []
        monkeypatch.setattr(QtWidgets.QApplication, 'quit', lambda *a: quit_calls.append(1))
        icon._on_exit()
        assert quit_calls == [1] and not icon.isVisible()

    def test_tooltip_names_the_project(self, icon):
        icon.format_tool_tip('Film')
        assert 'Film' in icon.toolTip()


def test_add_button_is_a_square_with_a_cached_icon(qapp):
    first = _buttons.AddButton()
    second = _buttons.AddButton()
    assert first.width() == first.height() > 0
    assert _buttons.AddButton._ICON is not None and not first.icon().isNull()
    assert second.icon().cacheKey() == first.icon().cacheKey()
