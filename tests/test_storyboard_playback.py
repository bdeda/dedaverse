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
"""Tests for playing a cut: the clock, the sound sent to the device, decoding, and the picture."""
import sys
import types
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import PySide6
import pytest
from PySide6 import QtCore, QtGui

from deda.core.viewer import _media
from deda.plugins.storyboard import SAMPLE_RATE, AudioClip, CameraMove, Transition, mix_audio
from deda.plugins.storyboard import _multimedia, _playback, _player_view, _sound_library
from deda.plugins.storyboard._playback import Player, PlayRange
from deda.plugins.storyboard._player_view import (ClipReader, FramePicture, PictureLayer, PlayerView, collect_frame,
                                                  paint_frame)
from deda.plugins.storyboard._sound_library import SoundLibrary
from storyboard_helpers import FakeDecoder, dissolve, fake_multimedia, make_cut, make_take, make_wav

FULL = (0.0, 0.0, 1.0, 1.0)
RED, BLUE, BLACK = (QtGui.QColor(name) for name in ('#ff0000', '#0000ff', '#000000'))


def solid(color, width=16, height=9):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(color))
    return image


class FakeSink:
    """An audio device with a buffer of 4800 samples that the test empties by hand."""

    def __init__(self, opens=True, free=4800):
        self.opens, self.free, self.stopped, self.data = opens, free, False, bytearray()

    def start(self):
        return self if self.opens else None

    def stop(self):
        self.stopped = True

    def bytesFree(self):
        return self.free * 4

    def write(self, data):
        self.data += data
        return len(data)

    @property
    def samples(self):
        return np.frombuffer(bytes(self.data), dtype=np.int16).reshape(-1, 2)


class TestPlayRange:
    def test_frames(self):
        once = PlayRange(first=10, end=20, start=15, fps=24)
        assert [once.frame_at(seconds) for seconds in (-1, 0, 1 / 24, 4.9 / 24, 5 / 24)] == [15, 15, 16, 19, None]
        loop = PlayRange(first=10, end=20, start=15, fps=24, loop=True)
        assert [loop.frame_at(count / 24) for count in (4, 5, 14, 15)] == [19, 10, 19, 10]

    def test_every_frame_is_shown_at_odd_rates(self):
        for fps in (23.976, 24, 25, 29.97, 60):
            span = PlayRange(0, 500, 0, fps)
            assert [span.frame_at(frame / fps) for frame in range(500)] == list(range(500))

    def test_sound_spans(self):
        frame = SAMPLE_RATE // 24
        once = PlayRange(first=1, end=4, start=2, fps=24)
        assert once.spans(0, 9999) == [(2 * frame, 2 * frame)] and once.spans(5 * frame, 10) == []
        loop = PlayRange(first=1, end=4, start=2, fps=24, loop=True)
        assert loop.spans(frame, 3 * frame) == [(3 * frame, frame), (frame, 2 * frame)]
        assert loop.spans(6 * frame, frame) == [(2 * frame, frame)]

    @pytest.mark.parametrize('args', [(0, 0, 0), (5, 9, 4), (0, 5, 5), (-1, 5, 0)])
    def test_rejects_empty_ranges(self, args):
        with pytest.raises(ValueError):
            PlayRange(*args, 24)


class TestPlayer:
    @pytest.fixture
    def rig(self, qapp):
        rig = SimpleNamespace(now=0.0, sink=FakeSink(), frames=[], states=[], said=[])
        rig.player = Player(clock=lambda: rig.now, open_sink=lambda: rig.sink)
        rig.player._timer.setInterval(10 ** 6)
        rig.player.frame_changed.connect(rig.frames.append)
        rig.player.playing_changed.connect(rig.states.append)
        rig.player.message.connect(rig.said.append)
        rig.cut = make_cut((24,))
        rig.cut.audio = [AudioClip('a', 'a.wav', 2, 10)]
        rig.sounds = {'a.wav': np.arange(2 * SAMPLE_RATE, dtype=np.int16).reshape(-1, 2)}
        yield rig
        rig.player.stop()

    def at(self, rig, seconds):
        rig.now = seconds
        rig.player.tick()

    def test_plays_to_the_end_and_stops(self, rig):
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 20, 24))
        for seconds in (0.01, 1 / 24, 3 / 24, 4 / 24):
            self.at(rig, seconds)
        assert rig.frames == [20, 21, 23] and rig.states == [True, False]
        assert rig.sink.stopped and not rig.player.playing
        self.at(rig, 9)
        rig.player.stop()
        assert rig.states == [True, False]

    def test_sends_the_mix_in_order(self, rig):
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 0, 24))
        for step in range(1, 5):
            self.at(rig, step * 0.1)
        sent = rig.sink.samples
        assert len(sent) == 5 * 4800 and np.array_equal(sent, mix_audio(rig.cut, rig.sounds, 0, len(sent)))

    def test_skips_sound_that_is_late_after_a_stall(self, rig):
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 0, 24))
        self.at(rig, 0.105)
        assert len(rig.sink.samples) == 9600
        self.at(rig, 0.5)
        late = rig.sink.samples[9600:]
        assert np.array_equal(late, mix_audio(rig.cut, rig.sounds, SAMPLE_RATE // 2, 4800))

    def test_a_full_device_gets_nothing(self, rig):
        rig.sink.free = 0
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 0, 24))
        assert not rig.sink.data

    @pytest.mark.parametrize('sink', [None, FakeSink(opens=False)])
    def test_plays_silently_without_a_device(self, rig, sink):
        rig.sink = sink
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 0, 24))
        self.at(rig, 1 / 24)
        assert rig.frames == [0, 1] and 'without sound' in rig.said[0]

    def test_no_device_is_opened_for_a_silent_cut(self, rig):
        rig.cut.audio.clear()
        rig.sink = None
        rig.player.play(rig.cut, rig.sounds, PlayRange(0, 24, 0, 24))
        assert not rig.said

    def test_open_audio_sink(self, qapp):
        def opened(null=False, supported=True):
            sinks = []
            device = SimpleNamespace(isNull=lambda: null, isFormatSupported=lambda _format: supported)
            module = fake_multimedia(
                QMediaDevices=SimpleNamespace(defaultAudioOutput=lambda: device),
                QAudioSink=lambda *_args: sinks.append(SimpleNamespace(setBufferSize=sinks.append)) or sinks[0])
            with patch.object(_playback, 'load_multimedia', return_value=module):
                return _playback.open_audio_sink(), sinks
        sink, seen = opened()
        assert sink is seen[0] and seen[1] == 48000
        assert opened(null=True)[0] is None and opened(supported=False)[0] is None
        with patch.object(_playback, 'load_multimedia', return_value=None):
            assert _playback.open_audio_sink() is None


class TestMultimedia:
    def test_missing_system_libraries_are_not_fatal(self, monkeypatch):
        module = types.ModuleType('PySide6.QtMultimedia')
        monkeypatch.setitem(sys.modules, 'PySide6.QtMultimedia', module)
        monkeypatch.setattr(PySide6, 'QtMultimedia', module, raising=False)
        assert _multimedia.load_multimedia() is module
        monkeypatch.setitem(sys.modules, 'PySide6.QtMultimedia', None)
        monkeypatch.delattr(PySide6, 'QtMultimedia')
        assert _multimedia.load_multimedia() is None


class TestSoundLibrary:
    def wait(self, library, *files):
        done = []
        loop = QtCore.QEventLoop()
        library.ready.connect(lambda file: done.append((file, '')))
        library.failed.connect(lambda file, why: done.append((file, why)))
        timer = QtCore.QTimer()
        timer.timeout.connect(lambda: loop.quit() if len(done) >= len(set(files)) else None)
        timer.start(5)
        QtCore.QTimer.singleShot(10000, loop.quit)
        for file in files:
            library.request(file)
        loop.exec()
        timer.stop()
        return dict(done)

    @pytest.fixture(autouse=True, params=['fake', 'real'])
    def multimedia(self, request):
        """Run every test with a stand-in, and again with Qt's own decoder where it can be loaded."""
        if request.param == 'fake':
            with patch.object(_sound_library, 'load_multimedia', return_value=fake_multimedia()):
                yield request.param
        elif _multimedia.load_multimedia() is None:
            pytest.skip('QtMultimedia cannot be loaded here')
        else:
            yield request.param

    @pytest.fixture
    def library(self, qapp, tmp_path):
        library = SoundLibrary()
        library.open(tmp_path)
        yield library
        library.close()

    def test_says_so_when_sound_is_not_supported(self, library, tmp_path):
        make_wav(tmp_path / 'a.wav')
        with patch.object(_sound_library, 'load_multimedia', return_value=None):
            assert 'not supported on this computer' in self.wait(library, 'a.wav')['a.wav']

    def test_decodes_and_resamples(self, library, tmp_path, multimedia):
        make_wav(tmp_path / 'a.wav', 0.5)
        make_wav(tmp_path / 'b.wav', 0.5, rate=24000 if multimedia == 'real' else 48000)
        assert self.wait(library, 'a.wav', 'b.wav', 'b.wav') == {'a.wav': '', 'b.wav': ''}
        assert library.sounds['a.wav'].shape == (24000, 2) and (library.sounds['a.wav'] == 8000).all()
        assert abs(len(library.sounds['b.wav']) - 24000) < 100
        assert library.envelopes['a.wav'][10] == pytest.approx(8000 / 32768)
        library.request('a.wav')
        assert library._current is None and not library._queue

    def test_reports_files_it_cannot_read_and_goes_on(self, library, tmp_path):
        (tmp_path / 'text.wav').write_bytes(b'not a sound')
        make_wav(tmp_path / 'a.wav')
        make_wav(tmp_path / 'empty.wav', 0)
        done = self.wait(library, 'text.wav', 'none.wav', '../x.wav', 'empty.wav', 'a.wav')
        assert 'missing' in done['none.wav'] and 'inside the project' in done['../x.wav']
        assert done['text.wav'] and done['empty.wav'] and done['a.wav'] == ''
        library._on_error()
        library._current, library._decoder = 'quiet.wav', FakeDecoder()
        library._on_error()
        assert library._current == 'quiet.wav'
        library._on_finished()
        assert library._errors['quiet.wav'] == 'it holds no sound'

    def test_closing_while_decoding_then_opening_again(self, qapp, tmp_path):
        make_wav(tmp_path / 'one' / 'a.wav', 20)
        make_wav(tmp_path / 'two' / 'a.wav', 0.5, level=5)
        library = SoundLibrary()
        library.request('a.wav')
        for _ in range(20):
            library.open(tmp_path / 'one')
            library.request('a.wav')
            qapp.processEvents()
            library.open(tmp_path / 'two')
            assert self.wait(library, 'a.wav') == {'a.wav': ''}
            assert library.sounds['a.wav'].shape == (24000, 2) and (library.sounds['a.wav'] == 5).all()
        library.close()
        qapp.processEvents()
        assert not library.sounds


class FakeSource:
    kind = 'video'
    first_frame, last_frame, fps = 1, 10, 12.0

    def __init__(self):
        self.asked, self.closed = [], False

    def read_frame(self, frame):
        self.asked.append(frame)
        if frame == 9:
            raise _media.MediaError('broken')
        return _media.Frame(np.full((2, 2, 4), frame, dtype=np.uint8))

    def close(self):
        self.closed = True


class TestClipReader:
    def test_reads_by_time_and_never_asks_twice(self, tmp_path):
        source, take = FakeSource(), make_take()
        reader = ClipReader(tmp_path)
        with patch.object(_player_view._media, 'open_media', return_value=source) as opened:
            for frame in (0, 1, 2, 3, 99):
                reader.read(take, frame, 24.0)
            assert source.asked == [1, 2, 10] and opened.call_count == 1
            assert reader.read(take, 16, 24.0) is reader._last[take.file][1]
        reader.close()
        assert source.closed

    def test_sequences_go_frame_by_frame_and_missing_files_give_nothing(self, tmp_path):
        source = FakeSource()
        source.kind = 'sequence'
        reader = ClipReader(tmp_path)
        with patch.object(_player_view._media, 'open_media', return_value=source):
            reader.read(make_take(), 3, 24.0)
            assert source.asked == [4]
            reader._last.clear()
            assert reader.read(make_take(), 8, 24.0) is None
        other = make_take('gone')
        assert reader.read(other, 0, 24.0) is None and reader.read(other, 0, 24.0) is None
        reader.close()


class TestCollect:
    def collect(self, cut, frame, stage='best', clips=None):
        clips = clips or SimpleNamespace(read=lambda *_args: None)
        return collect_frame(cut, frame, stage, lambda plate: solid('#ff0000' if plate.id == 'p0' else '#0000ff'), clips)

    def test_a_plate_with_its_camera_move(self):
        cut = make_cut((11,))
        cut.shots[0].plates[0].move = CameraMove('push', FULL, (0.25, 0.25, 0.5, 0.5))
        layer, = self.collect(cut, 10).layers
        assert (layer.crop, layer.stage, layer.role) == ((0.25, 0.25, 0.5, 0.5), 'boards', 'solo')
        assert self.collect(cut, 99).layers == ()

    def test_a_transition_has_both_shots(self):
        cut = make_cut((10, 10), {1: Transition('wipe', 4, params={'direction': 'left'})})
        picture = self.collect(cut, 9)
        assert [layer.role for layer in picture.layers] == ['outgoing', 'incoming']
        assert picture.transition == 'wipe' and picture.params == {'direction': 'left'}

    def test_falls_back_to_the_best_readable_stage(self):
        cut = make_cut((10,))
        shot = cut.shots[0]
        shot.blockout, shot.takes = make_take('b', 'blockout'), [make_take('t', status='picked')]
        for readable, stage, expected in (({'b', 't'}, 'best', 'final'), ({'b'}, 'best', 'blockout'),
                                          (set(), 'best', 'boards'), ({'b', 't'}, 'boards', 'boards')):
            clips = SimpleNamespace(read=lambda take, *_args, known=readable: solid('#00ff00') if take.id in known else None)
            assert self.collect(cut, 0, stage, clips).layers[0].stage == expected
        shot.blockout = None
        assert self.collect(cut, 0).layers[0].stage == 'boards'

    def test_a_shot_with_nothing_to_show(self):
        cut = make_cut((10,))
        failing = collect_frame(cut, 0, 'best', lambda _plate: (_ for _ in ()).throw(ValueError('gone')), None)
        cut.shots[0].plates.clear()
        for picture in (failing, self.collect(cut, 0)):
            assert picture.layers[0].image is None and picture.layers[0].stage == ''


class TestPaint:
    def paint(self, kind='', progress=0.0, params=None, layers=None, size=(160, 90)):
        layers = layers or (PictureLayer(solid(RED), FULL, 'outgoing', 1 - progress, 'A', 'boards'),
                            PictureLayer(solid(BLUE), FULL, 'incoming', progress, 'B', 'boards'))
        image = QtGui.QImage(*size, QtGui.QImage.Format.Format_RGB32)
        image.fill(QtGui.QColor('#123456'))
        painter = QtGui.QPainter(image)
        paint_frame(painter, QtCore.QRectF(0, 0, *size), FramePicture(160, 90, layers, kind, progress, params or {}))
        painter.end()
        return image

    def test_dissolve_mixes(self):
        color = self.paint('dissolve', 0.25).pixelColor(80, 45)
        assert color.red() == pytest.approx(191, abs=2) and color.blue() == pytest.approx(64, abs=2)

    @pytest.mark.parametrize('direction, new, old', [
        ('right', (150, 45), (10, 45)), ('left', (10, 45), (150, 45)), ('top', (80, 5), (80, 85)),
        ('bottom', (80, 85), (80, 5)), ('odd', (150, 45), (10, 45))])
    @pytest.mark.parametrize('kind', ['wipe', 'push'])
    def test_wipe_and_push_come_from_a_side(self, kind, direction, new, old):
        image = self.paint(kind, 0.5, {'direction': direction})
        assert image.pixelColor(*new) == BLUE and image.pixelColor(*old) == RED

    def test_dip_goes_through_a_color(self):
        layers = (PictureLayer(solid(RED), FULL, 'outgoing', 0.0, 'A', 'boards'),)
        assert self.paint('dip', 0.5, {'color': '#ffffff'}, layers).pixelColor(80, 45) == QtGui.QColor('#ffffff')
        assert self.paint('dip', 0.5, {'color': 'nonsense'}, layers).pixelColor(80, 45) == BLACK

    def test_keeps_proportions_and_crops(self):
        half = solid(RED)
        for x in range(8, 16):
            for y in range(9):
                half.setPixelColor(x, y, BLUE)
        layers = (PictureLayer(half, (0.5, 0.0, 0.5, 1.0), 'solo', 1.0, 'A', 'boards'),)
        image = self.paint(layers=layers, size=(160, 200))
        assert image.pixelColor(80, 100) == BLUE and image.pixelColor(5, 100) == BLACK
        assert image.pixelColor(80, 5) == QtGui.QColor('#123456')

    def test_says_when_there_is_nothing(self):
        image = self.paint(layers=(PictureLayer(None, FULL, 'solo', 1.0, 'SH0010', ''),), size=(320, 180))
        assert any(image.pixelColor(x, y) != BLACK for x in range(100, 220) for y in range(60, 120))


class TestPlayerView:
    def test_keeps_only_the_newest_request_while_reading(self, qapp):
        view = PlayerView()
        view.resize(160, 90)
        cut, read = make_cut((10,)), []

        def load(_plate):
            read.append(1)
            if len(read) == 1:
                # What happens when the event loop runs while a video frame is read.
                view.show_frame(cut, 3, 'best', load, None)
                view._next()
                view.show_frame(cut, 5, 'best', load, None)
            return solid(RED)

        with patch.object(_player_view, 'collect_frame', wraps=collect_frame) as collect:
            view.show_frame(cut, 1, 'best', load, None)
            assert view.picture is not None and not view._busy
            qapp.processEvents()
            assert [call.args[1] for call in collect.call_args_list] == [1, 5]
        assert view.grab().toImage().pixelColor(80, 45) == RED
        view.clear()
        view._next()
        assert view.picture is None and view.grab().toImage().pixelColor(80, 45) != RED

    def test_dissolve_from_a_cut(self, qapp):
        view = PlayerView()
        cut = make_cut((10, 10), {1: dissolve(4)})
        view.show_frame(cut, 10, 'best', lambda _plate: solid(RED), None)
        assert len(view.picture.layers) == 2
