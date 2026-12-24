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
"""Unit tests for deda.core.operation._server module."""

import json
import subprocess
import unittest
import urllib.request
from unittest.mock import MagicMock, patch

import pytest

from deda.core.operation import OperationServer, TaskStatus, discover_tasks, set_task_status


class _FakeResult:
    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.stdout = ''
        self.stderr = ''

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class TestOperationServer(unittest.TestCase):
    """Test the OperationServer tick loop and HTTP endpoints."""

    def test_module_imports(self):
        try:
            from deda.core.operation import _server  # noqa: F401
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")

    def test_tick_once_with_no_tasks(self):
        try:
            from deda.core.operation._server import OperationServer
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")
        runner = MagicMock()
        op = OperationServer(runner=runner, discover=lambda: [], ready=lambda t: True)
        dispatched = op.tick_once()
        self.assertEqual(dispatched, 0)
        self.assertEqual(op.status.tick_count, 1)
        runner.run.assert_not_called()

    def test_tick_once_dispatches_ready_tasks(self):
        try:
            from deda.core.operation._server import OperationServer
            from deda.core.operation._tasks import Task
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")
        runner = MagicMock()
        runner.run.return_value = _FakeResult(returncode=0)
        tasks = [Task(id='t1', title='A', body='B')]
        op = OperationServer(runner=runner, discover=lambda: tasks, ready=lambda t: True)
        dispatched = op.tick_once()
        self.assertEqual(dispatched, 1)
        runner.run.assert_called_once()
        self.assertEqual(op.status.last_tick_dispatched, 1)
        self.assertIn('t1:0', op.status.dispatch_log)

    def test_tick_once_skips_not_ready(self):
        try:
            from deda.core.operation._server import OperationServer
            from deda.core.operation._tasks import Task
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")
        runner = MagicMock()
        tasks = [Task(id='t1', title='A', body='B')]
        op = OperationServer(
            runner=runner, discover=lambda: tasks, ready=lambda t: False
        )
        dispatched = op.tick_once()
        self.assertEqual(dispatched, 0)
        runner.run.assert_not_called()

    def test_tick_once_catches_discover_errors(self):
        try:
            from deda.core.operation._server import OperationServer
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")

        def bad_discover():
            raise RuntimeError('boom')

        runner = MagicMock()
        op = OperationServer(runner=runner, discover=bad_discover)
        dispatched = op.tick_once()
        self.assertEqual(dispatched, 0)
        self.assertIsNotNone(op.status.last_error)
        self.assertIn('discover', op.status.last_error)

    def test_tick_once_catches_task_errors(self):
        try:
            from deda.core.operation._server import OperationServer
            from deda.core.operation._tasks import Task
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")
        runner = MagicMock()
        runner.run.side_effect = RuntimeError('copilot exploded')
        tasks = [Task(id='t1', title='A', body='B')]
        op = OperationServer(runner=runner, discover=lambda: tasks, ready=lambda t: True)
        dispatched = op.tick_once()
        self.assertEqual(dispatched, 0)
        self.assertIsNotNone(op.status.last_error)
        self.assertIn('t1', op.status.last_error)

    def test_http_status_and_tick_endpoints(self):
        try:
            from deda.core.operation._server import OperationServer
        except (ImportError, ModuleNotFoundError) as e:
            self.skipTest(f"Optional dependencies not available: {e}")

        runner = MagicMock()
        # Use a long interval so the background loop doesn't tick during the test.
        op = OperationServer(
            runner=runner,
            discover=lambda: [],
            ready=lambda t: True,
            interval_sec=3600,
        )
        # Bind to an ephemeral port.
        host, port = op.start(host='127.0.0.1', port=0)
        try:
            with urllib.request.urlopen(
                f'http://{host}:{port}/status', timeout=5
            ) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode('utf-8'))
            self.assertIn('tick_count', body)
            self.assertTrue(body['running'])

            req = urllib.request.Request(
                f'http://{host}:{port}/tick', method='POST', data=b''
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode('utf-8'))
            self.assertEqual(body['dispatched'], 0)
        finally:
            op.stop(timeout=2.0)


@pytest.fixture
def tasks_dir(tmp_path):
    """A tasks folder with one open task."""
    (tmp_path / 'task1').mkdir()
    (tmp_path / 'task1' / 'task.md').write_text('---\ntitle: A\nstatus: Open\n---\n\nbody\n', encoding='utf-8')
    return tmp_path


def server(tasks_dir, run):
    runner = MagicMock()
    runner.run.side_effect = run
    return OperationServer(runner=runner, discover=lambda: discover_tasks(tasks_dir), interval_sec=3600), runner


def status_of(tasks_dir):
    return discover_tasks(tasks_dir)[0].status


class TestTasksRunOnce:
    """A task is claimed before it runs, so no later or simultaneous tick runs it again."""

    @pytest.mark.parametrize('returncode, after', [(0, TaskStatus.READY_FOR_REVIEW), (1, TaskStatus.BLOCKED)])
    def test_a_finished_task_waits_for_a_person(self, tasks_dir, returncode, after):
        seen = []
        op, runner = server(tasks_dir, lambda _p: seen.append(status_of(tasks_dir)) or _FakeResult(returncode))
        assert [op.tick_once(), op.tick_once()] == [1, 0]
        assert seen == [TaskStatus.IN_PROGRESS] and runner.run.call_count == 1
        assert status_of(tasks_dir) is after

    def test_a_run_that_fails_part_way_is_blocked(self, tasks_dir):
        op, runner = server(tasks_dir, subprocess.TimeoutExpired('copilot', 600))
        op.tick_once()
        op.tick_once()
        assert runner.run.call_count == 1 and status_of(tasks_dir) is TaskStatus.BLOCKED
        assert 'task1' in op.status.last_error

    def test_a_task_stays_open_when_copilot_cannot_start(self, tasks_dir):
        op, runner = server(tasks_dir, [FileNotFoundError('copilot CLI not found'), _FakeResult()])
        assert op.tick_once() == 0 and status_of(tasks_dir) is TaskStatus.OPEN
        assert op.tick_once() == 1 and status_of(tasks_dir) is TaskStatus.READY_FOR_REVIEW

    def test_a_task_whose_template_is_missing_is_not_run(self, tasks_dir):
        op, runner = server(tasks_dir, [])
        with patch('deda.core.operation._server.compose_prompt', side_effect=FileNotFoundError('no template')):
            assert op.tick_once() == 0
        assert not runner.run.called and status_of(tasks_dir) is TaskStatus.OPEN

    def test_a_status_set_during_the_run_is_kept(self, tasks_dir):
        def close(_prompt):
            set_task_status(discover_tasks(tasks_dir)[0], TaskStatus.CLOSED)
            return _FakeResult()
        server(tasks_dir, close)[0].tick_once()
        assert status_of(tasks_dir) is TaskStatus.CLOSED

    def test_a_task_that_cannot_be_claimed_is_not_run(self, tasks_dir):
        op, runner = server(tasks_dir, [])
        with patch('deda.core.operation._server.set_task_status', side_effect=PermissionError('read-only')):
            assert op.tick_once() == 0
        assert not runner.run.called and 'read-only' in op.status.last_error

    def test_a_task_closed_after_discovery_is_not_run(self, tasks_dir):
        found = discover_tasks(tasks_dir)
        set_task_status(discover_tasks(tasks_dir)[0], TaskStatus.CLOSED)
        runner = MagicMock()
        assert OperationServer(runner=runner, discover=lambda: found).tick_once() == 0
        assert not runner.run.called

    def test_a_tick_during_another_does_nothing(self, tasks_dir):
        inner = []
        op, runner = server(tasks_dir, lambda _p: inner.append(op.tick_once()) or _FakeResult())
        assert op.tick_once() == 1
        assert inner == [0] and runner.run.call_count == 1 and op.status.tick_count == 1


if __name__ == '__main__':
    unittest.main()
