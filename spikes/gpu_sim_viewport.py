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
"""Throwaway spike: can Warp and the Dedaverse viewport share a frame, and how fast is the GPU?

Run from a checkout, with a USD build that has usdview and with ``pip install warp-lang``::

    python spikes/gpu_sim_viewport.py

A window opens for a few seconds. The last line on stdout is one JSON object, also saved as ``spike.json`` beside
``spike.png`` in the current directory, replacing any there. Everything else goes to stderr. ``false`` means a probe
was tried and failed, ``null`` that there is no result, and ``errors`` says why. ``--allow-cpu`` checks the logic
without an NVIDIA GPU, on much smaller grids.

The probes run in three child processes (viewport, 128 solver, 256 solver), so a crash, hang or lack of memory in one
cannot take the others or the JSON with it.
"""
import argparse
import ctypes
import faulthandler
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path

REQUIRED_KEYS = ('depth_min', 'depth_max', 'depth_blit_ok', 'gl_interop_ok', 'gl_renderer', 'cuda_device',
                 'ms_raymarch_128', 'ms_step_128', 'ms_step_256', 'ms_pressure_256', 'peak_gpu_gb')
CG_ITERATIONS = 40
CUBE_HALF = 1.0  # UsdGeom.Cube is 2 units wide by default
DEPTH_TOLERANCE = 0.02  # scene units; the cube is 2 wide
FAULT = os.environ.get('GPU_SIM_SPIKE_FAULT', '')  # testing only: 'blit' or 'zero_depth' breaks the depth on purpose
PAINTS_PER_MODE = 12
SOLVER_STEPS = 100
SOLVER_LOOP_SECONDS = 150.0  # stop a very slow solver early and report how many steps were timed
SPHERE_CENTER = (1.0, 0.25, 0.35)  # straddles the cube's front face and its right side
SPHERE_RADIUS = 1.1
WINDOW_SIZE = (1280, 720)
WORKER_SECONDS = {'viewport': 300.0, 'solver128': 240.0, 'solver256': 300.0}

VERTEX_SHADER = """#version 330 core
void main() {
    vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
    gl_Position = vec4(p, 0.0, 1.0);
}"""
FRAGMENT_SHADER = """#version 330 core
uniform sampler2D image;
out vec4 color;
void main() { color = texelFetch(image, ivec2(gl_FragCoord.xy), 0); }"""


class Overlay:
    """Resolves the scene's depth, raymarches against it with Warp, and blends the result over the frame."""

    def __init__(self, report: 'Report', march: Callable | None, device) -> None:
        self.report = report
        self.march = march  # march(depth_array, out_array, matrix, viewport), or None when Warp is unavailable
        self.device = device
        self.mode = 'copy'  # 'interop' or 'copy'
        self.verify = False
        self.fake_depth = False  # use a depth of all 1.0, because the scene's could not be read
        self.allocated_fake = False
        self.register_failed = False
        self.paints = 0
        self.depth = None  # numpy, bottom row first
        self.image = None
        self.matrix = None
        self.viewport = None
        self.registered = {}
        self.times = {'interop': [], 'copy': []}
        self.size = None
        self.depth_format = None
        self.gl_objects = {}

    def close(self) -> None:
        """Free everything. The widget's OpenGL context must be current."""
        from OpenGL import GL
        self.registered.clear()  # unregisters from CUDA, which must precede deleting the buffers
        objects, self.gl_objects = self.gl_objects, {}
        if 'fbo' in objects:
            GL.glDeleteFramebuffers(1, [objects['fbo']])
        if 'depth_rb' in objects:
            GL.glDeleteRenderbuffers(1, [objects['depth_rb']])
        if 'texture' in objects:
            GL.glDeleteTextures([objects['texture']])
        for name in ('depth_pbo', 'image_pbo'):
            if name in objects:
                GL.glDeleteBuffers(1, [objects[name]])
        if 'vao' in objects:
            GL.glDeleteVertexArrays(1, [objects['vao']])
        if 'program' in objects:
            GL.glDeleteProgram(objects['program'])
        self.size = None

    def paint(self, view_projection) -> None:
        """Stand-in for ``_StageView.DrawAxis``: called with the scene drawn and the widget's framebuffer bound."""
        import numpy as np
        from OpenGL import GL
        stale_errors = 0
        while GL.glGetError() != GL.GL_NO_ERROR and stale_errors < 32:  # errors that are not ours
            stale_errors += 1
        if stale_errors:
            self.report.values['gl_errors_before_overlay'] = stale_errors
        saved = _save_gl_state()
        try:
            self.matrix = np.array(view_projection, dtype=np.float64).reshape(4, 4).T  # to column vectors
            self.viewport = saved['viewport']
            GL.glFinish()
            start = time.perf_counter()
            self._resolve_depth(saved['draw_fbo'])
            if self.march:
                if self.mode == 'interop':
                    self._march_interop()
                else:
                    self._march_copy()
                self._blend(saved['draw_fbo'])
            GL.glFinish()
            self.times[self.mode].append((time.perf_counter() - start) * 1000.0)
            self.paints += 1
        finally:
            _restore_gl_state(saved)
            changed = [key for key, value in _save_gl_state().items() if value != saved[key]]
            self.report.values['gl_state_restored'] = not changed
            if changed:
                self.report.errors['gl_state'] = f'not restored: {changed}'

    def register(self) -> None:
        """Share both pixel buffers with CUDA.

        Raises:
            RuntimeError: If OpenGL and CUDA cannot share them, for example because they run on different GPUs.
        """
        import warp as wp
        self.register_failed = True
        self.registered = {
            'depth_pbo': wp.RegisteredGLBuffer(self.gl_objects['depth_pbo'], self.device,
                                               wp.RegisteredGLBuffer.READ_ONLY, fallback_to_copy=False),
            'image_pbo': wp.RegisteredGLBuffer(self.gl_objects['image_pbo'], self.device,
                                               wp.RegisteredGLBuffer.WRITE_DISCARD, fallback_to_copy=False),
        }
        self.register_failed = False

    def _allocate(self, bound_fbo: int) -> None:
        """Create the resolve framebuffer in the same depth format as the widget's, or the blit is an error."""
        from OpenGL import GL
        info = _depth_attachment(bound_fbo)
        size = info.pop('size', None) or (self.viewport[0] + self.viewport[2], self.viewport[1] + self.viewport[3])
        if size == self.size and self.allocated_fake == self.fake_depth:
            return
        self.close()
        self.report.values.update(framebuffer_id=bound_fbo, framebuffer_size=list(size), **info)
        if not self.fake_depth:
            self._allocate_resolve(bound_fbo, size, info.get('depth_format'))
        self._allocate_images(size)
        self.size, self.allocated_fake = size, self.fake_depth

    def _allocate_images(self, size: tuple[int, int]) -> None:
        """Create the two shared pixel buffers, and what is needed to draw the image."""
        import numpy as np
        from OpenGL import GL
        width, height = size
        objects = self.gl_objects
        for name, floats in (('depth_pbo', 1), ('image_pbo', 4)):
            objects[name] = int(GL.glGenBuffers(1))
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, objects[name])
            # The depth buffer starts as all 1.0, "nothing in the way", and stays so when the depth is fake.
            data = np.ones(width * height, dtype=np.float32) if name == 'depth_pbo' else None
            GL.glBufferData(GL.GL_PIXEL_PACK_BUFFER, width * height * floats * 4, data, GL.GL_DYNAMIC_DRAW)
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)
        GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
        objects['texture'] = int(GL.glGenTextures(1))
        GL.glBindTexture(GL.GL_TEXTURE_2D, objects['texture'])
        for name in (GL.GL_TEXTURE_MIN_FILTER, GL.GL_TEXTURE_MAG_FILTER):
            GL.glTexParameteri(GL.GL_TEXTURE_2D, name, GL.GL_NEAREST)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA32F, width, height, 0, GL.GL_RGBA, GL.GL_FLOAT, None)
        objects['vao'] = int(GL.glGenVertexArrays(1))
        objects['program'] = _build_program()

    def _allocate_resolve(self, bound_fbo: int, size: tuple[int, int], bound_format: int | None) -> None:
        """Create the single-sample framebuffer, trying depth formats until one accepts the blit."""
        from OpenGL import GL
        width, height = size
        objects = self.gl_objects
        formats = [bound_format, GL.GL_DEPTH24_STENCIL8, GL.GL_DEPTH_COMPONENT24,
                   GL.GL_DEPTH32F_STENCIL8, GL.GL_DEPTH_COMPONENT32F]
        objects['fbo'] = int(GL.glGenFramebuffers(1))
        objects['depth_rb'] = int(GL.glGenRenderbuffers(1))
        GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, objects['depth_rb'])
        failures = []
        for depth_format in dict.fromkeys(int(f) for f in formats if f):
            try:
                GL.glRenderbufferStorage(GL.GL_RENDERBUFFER, depth_format, width, height)
                GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, objects['fbo'])
                GL.glFramebufferRenderbuffer(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT, GL.GL_RENDERBUFFER,
                                             objects['depth_rb'])
                GL.glDrawBuffer(GL.GL_NONE)
                GL.glReadBuffer(GL.GL_NONE)
                status = int(GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER))
                if status != GL.GL_FRAMEBUFFER_COMPLETE:
                    raise RuntimeError(f'framebuffer status {status:#x}')
                _blit_depth(bound_fbo, objects['fbo'], width, height)
                self.depth_format = depth_format
                break
            except (GL.GLError, RuntimeError) as err:
                failures.append(f'{depth_format:#x}: {_short(err)}')
        else:
            self.close()
            raise RuntimeError('no depth format could be blitted: ' + '; '.join(failures))
        self.report.values['resolve_depth_format'] = f'{self.depth_format:#x}'

    def _blend(self, target_fbo: int) -> None:
        """Draw the image over the target with premultiplied alpha."""
        from OpenGL import GL
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, target_fbo)
        GL.glViewport(0, 0, *self.size)
        for name in (GL.GL_DEPTH_TEST, GL.GL_CULL_FACE, GL.GL_SCISSOR_TEST, GL.GL_STENCIL_TEST,
                     GL.GL_FRAMEBUFFER_SRGB, GL.GL_POLYGON_SMOOTH, GL.GL_SAMPLE_ALPHA_TO_COVERAGE):
            GL.glDisable(name)  # the viewer leaves the last two on, and they would corrupt the blend
        GL.glDepthMask(GL.GL_FALSE)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendEquation(GL.GL_FUNC_ADD)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glUseProgram(self.gl_objects['program'])
        GL.glUniform1i(GL.glGetUniformLocation(self.gl_objects['program'], 'image'), 0)
        GL.glBindVertexArray(self.gl_objects['vao'])
        GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)

    def _march_copy(self) -> None:
        """Raymarch with the depth and the image copied through system memory."""
        import numpy as np
        import warp as wp
        from OpenGL import GL
        out = wp.empty(self.depth.shape, dtype=wp.vec4, device=self.device)
        self.march(wp.array(self.depth, dtype=wp.float32, device=self.device), out, self.matrix, self.viewport)
        self.image = np.ascontiguousarray(out.numpy(), dtype=np.float32)
        GL.glTexSubImage2D(GL.GL_TEXTURE_2D, 0, 0, 0, *self.size, GL.GL_RGBA, GL.GL_FLOAT, self.image)

    def _march_interop(self) -> None:
        """Raymarch with both pixel buffers mapped into Warp, so nothing leaves the GPU."""
        import numpy as np
        import warp as wp
        from OpenGL import GL
        if not self.registered:
            self.register()
        width, height = self.size
        depth_buffer, image_buffer = self.registered['depth_pbo'], self.registered['image_pbo']
        depth = depth_buffer.map(dtype=wp.float32, shape=(height, width))
        try:
            image = image_buffer.map(dtype=wp.vec4, shape=(height, width))
            try:
                self.march(depth, image, self.matrix, self.viewport)
                wp.synchronize_device(self.device)
            finally:
                image_buffer.unmap()
        finally:
            depth_buffer.unmap()
        GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, self.gl_objects['image_pbo'])
        GL.glTexSubImage2D(GL.GL_TEXTURE_2D, 0, 0, 0, width, height, GL.GL_RGBA, GL.GL_FLOAT, ctypes.c_void_p(0))
        if self.verify:  # what OpenGL sees in the buffer, for comparison with a plain Warp array
            self.image = np.zeros((height, width, 4), dtype=np.float32)
            # As bytes: PyOpenGL copies any other type into a too-small byte array, and 3.1 then overruns it.
            GL.glGetBufferSubData(GL.GL_PIXEL_UNPACK_BUFFER, 0, self.image.nbytes,
                                  self.image.reshape(-1).view(np.uint8))
        GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)

    def _resolve_depth(self, bound_fbo: int) -> None:
        """Blit the multisampled depth to one sample per pixel, then read it into numpy or the shared buffer."""
        import numpy as np
        from OpenGL import GL
        GL.glDisable(GL.GL_SCISSOR_TEST)  # it would clip the blit
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for name in (GL.GL_PACK_ALIGNMENT, GL.GL_UNPACK_ALIGNMENT):
            GL.glPixelStorei(name, 4)
        self._allocate(bound_fbo)
        width, height = self.size
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.gl_objects['texture'])
        if self.fake_depth:
            self.depth = np.ones((height, width), dtype=np.float32)
            return
        _blit_depth(bound_fbo, self.gl_objects['fbo'], width, height)
        GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, self.gl_objects['fbo'])
        if self.mode == 'interop' and self.march:
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, self.gl_objects['depth_pbo'])
            GL.glReadPixels(0, 0, width, height, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT, ctypes.c_void_p(0))
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)
        if self.mode == 'copy' or self.verify or not self.march:
            self.depth = np.zeros((height, width), dtype=np.float32)
            GL.glReadPixels(0, 0, width, height, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT, self.depth)
            if FAULT == 'zero_depth':
                self.depth[:] = 0.0


class Report:
    """Results of one child process, saved after every probe so that a crash loses nothing already measured."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.values = {}
        self.errors = {}
        self.stage = 'start'

    def probe(self, name: str, function: Callable, *args) -> object:
        """Run one probe. A failure is recorded and None is returned."""
        self.stage = name
        self.save()
        try:
            return function(*args)
        except Exception as err:  # any failure at all is a result here
            traceback.print_exc()
            self.errors[name] = _short(err)
            return None
        finally:
            self.save()

    def save(self) -> None:
        """Write the results so far."""
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(_plain({'values': self.values, 'errors': self.errors, 'stage': self.stage})),
                             encoding='utf-8')
        os.replace(temporary, self.path)


def main() -> int:
    """Run every probe in child processes and print the merged JSON object."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--allow-cpu', action='store_true', help='without a CUDA GPU, test the logic on the CPU')
    parser.add_argument('--timeout', type=float, default=900.0, help='overall limit in seconds (default 900)')
    parser.add_argument('--worker', choices=tuple(WORKER_SECONDS), help=argparse.SUPPRESS)
    parser.add_argument('--out', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--limit', type=float, default=300.0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        run_worker(args.worker, args.out, args.allow_cpu, args.limit)

    result = dict.fromkeys(REQUIRED_KEYS)
    result['cpu_run'] = False  # everything else is null until it has been tested
    errors = {}
    if FAULT:
        result['fault_injected'] = errors['fault_injected'] = FAULT
    for name in ('spike.png', 'spike.json'):  # an old result must not pass for a new one
        try:
            Path(name).unlink(missing_ok=True)
        except OSError as err:
            errors[f'old {name}'] = f'could not be deleted, so it may be out of date: {_short(err)}'
    peaks = []
    deadline = time.monotonic() + args.timeout
    try:
        with tempfile.TemporaryDirectory(prefix='gpu_sim_spike_', ignore_cleanup_errors=True) as folder:
            for worker, limit in WORKER_SECONDS.items():
                limit = min(limit, deadline - time.monotonic())
                if limit <= 0:
                    errors[worker] = 'not run: the overall time limit was reached'
                    continue
                data = _run_child(worker, Path(folder) / f'{worker}.json', args.allow_cpu, limit, errors)
                errors.update(data.get('errors', {}))
                values = data.get('values', {})
                peaks.append(values.get(f'warp_peak_gb_{worker}'))
                result.update({key: value for key, value in values.items() if value is not None})
    except KeyboardInterrupt:
        errors['interrupted'] = 'stopped from the keyboard'
    except Exception as err:  # the JSON must be printed whatever happens
        traceback.print_exc()
        errors['main'] = _short(err)

    result['peak_gpu_gb'] = max((peak for peak in peaks if peak is not None), default=None)
    if result['cpu_run']:
        result['note'] = 'CPU TEST RUN: cpu_timings used tiny grids and say nothing about a GPU.'
    result['errors'] = errors
    text = json.dumps(_plain(result))
    try:
        Path('spike.json').write_text(json.dumps(_plain(result), indent=2) + '\n', encoding='utf-8')
    except OSError as err:
        errors['spike.json'] = _short(err)
        text = json.dumps(_plain(result))
    sys.stderr.flush()
    print(text, flush=True)
    return 0


def run_worker(name: str, out: Path, allow_cpu: bool, limit: float) -> None:
    """Run one group of probes, then leave without the interpreter's shutdown, which can crash inside USD or Qt."""
    faulthandler.enable()
    # The parent enforces the limit too. This one works even if the parent is gone or a native call hangs.
    faulthandler.dump_traceback_later(limit, exit=True)
    report = Report(out)
    report.values['python'] = platform.python_version()
    report.values['platform'] = platform.platform()
    device = report.probe('warp', _choose_device, report, allow_cpu)
    if name == 'viewport':
        _viewport_probes(report, device)
    else:
        _solver_probes(report, device, int(name.removeprefix('solver')))
    report.stage = 'done'
    report.save()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def _analyse_depth(overlay: Overlay, report: Report) -> None:
    """Compare the resolved depth with where the cube must be, worked out from the camera alone."""
    import numpy as np
    depth = overlay.depth
    if depth is None:
        raise RuntimeError('no depth was read')
    report.values.update(depth_min=float(depth.min()), depth_max=float(depth.max()), depth_blit_ok=False)
    expected, distance, near, direction = _expected_cube(overlay.matrix, overlay.viewport, depth.shape)
    if not expected.any():
        raise RuntimeError('the cube is not in view, so the depth cannot be judged')
    share = float((depth[expected] < 1.0).mean())
    report.values['cube_pixels_with_depth'] = share
    report.values['background_pixels_with_depth'] = float((depth[~expected] < 1.0).mean())
    if share <= 0.95:
        raise RuntimeError(f'the blit ran, but only {share:.1%} of the cube\'s pixels have depth below 1.0')
    inverse = np.linalg.inv(overlay.matrix)
    x, y = _ndc(overlay.viewport, depth.shape)
    points = np.stack([x, y, depth.astype(np.float64) * 2.0 - 1.0, np.ones_like(x)], axis=-1) @ inverse.T
    measured = np.einsum('...i,...i', points[..., :3] / points[..., 3:] - near, direction)
    solid = expected & (depth < 1.0)
    error = float(np.median(np.abs(measured[solid] - distance[solid])))
    report.values['depth_error_median'] = error
    if not error < DEPTH_TOLERANCE:  # written this way round so that NaN fails
        raise RuntimeError(f'the blit ran, but its depth is {error:.3f} units from the cube\'s real surface')
    report.values['depth_blit_ok'] = True


def _analyse_picture(overlay: Overlay, march: Callable, device, report: Report) -> None:
    """Count the pixels where the cube hides the sphere, and where the sphere is in front of the cube."""
    import numpy as np
    import warp as wp
    depth = overlay.depth
    clear = wp.array(np.ones_like(depth), dtype=wp.float32, device=device)
    out = wp.empty(depth.shape, dtype=wp.vec4, device=device)
    march(clear, out, overlay.matrix, overlay.viewport)
    alone = out.numpy()[..., 3]
    composited = overlay.image[..., 3]
    on_cube = _expected_cube(overlay.matrix, overlay.viewport, depth.shape)[0]
    hidden = int((on_cube & (alone > 0.1) & (composited < 0.01)).sum())
    in_front = int((on_cube & (composited > 0.1)).sum())
    report.values.update(pixels_sphere_hidden_by_cube=hidden, pixels_sphere_in_front_of_cube=in_front,
                         composite_ok=hidden > 100 and in_front > 100)


def _blit_depth(source: int, target: int, width: int, height: int) -> None:
    """Resolve depth from one framebuffer to another. PyOpenGL raises GLError if OpenGL reports an error."""
    from OpenGL import GL
    GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, source)
    GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, target)
    how = GL.GL_LINEAR if FAULT == 'blit' else GL.GL_NEAREST  # OpenGL refuses to blit depth with GL_LINEAR
    GL.glBlitFramebuffer(0, 0, width, height, 0, 0, width, height, GL.GL_DEPTH_BUFFER_BIT, how)
    error = GL.glGetError()  # in case PyOpenGL's own checking is switched off
    if error != GL.GL_NO_ERROR:
        raise RuntimeError(f'glBlitFramebuffer: OpenGL error {int(error):#x}')


def _build_program() -> int:
    """Compile the full-screen blend shader."""
    from OpenGL import GL
    program = GL.glCreateProgram()
    for kind, source in ((GL.GL_VERTEX_SHADER, VERTEX_SHADER), (GL.GL_FRAGMENT_SHADER, FRAGMENT_SHADER)):
        shader = GL.glCreateShader(kind)
        GL.glShaderSource(shader, source)
        GL.glCompileShader(shader)
        if not GL.glGetShaderiv(shader, GL.GL_COMPILE_STATUS):
            raise RuntimeError(f'shader: {GL.glGetShaderInfoLog(shader)}')
        GL.glAttachShader(program, shader)
        GL.glDeleteShader(shader)
    GL.glLinkProgram(program)
    if not GL.glGetProgramiv(program, GL.GL_LINK_STATUS):
        raise RuntimeError(f'program: {GL.glGetProgramInfoLog(program)}')
    return int(program)


def _choose_device(report: Report, allow_cpu: bool):
    """Return the Warp device to use, and record it.

    Raises:
        RuntimeError: If there is no CUDA device and the CPU was not allowed.
    """
    import warp as wp
    wp.init()
    report.values['warp_version'] = wp.__version__
    if wp.is_cuda_available():
        device = wp.get_cuda_device()
        report.values.update(cuda_device=device.name, cpu_run=False,
                             cuda_devices=[d.name for d in wp.get_cuda_devices()],
                             gpu_total_gb=device.total_memory / 1e9, gpu_free_gb_at_start=device.free_memory / 1e9)
        return device
    if not allow_cpu:
        raise RuntimeError('Warp found no CUDA device. Use --allow-cpu to test the logic only.')
    report.values.update(cuda_device=None, cpu_run=True)
    return wp.get_device('cpu')


def _depth_attachment(fbo: int) -> dict:
    """Describe the depth buffer of a framebuffer. Returns what could be found out, possibly only the samples."""
    from OpenGL import GL
    info = {'framebuffer_samples': _get_int(GL.GL_SAMPLES)}
    if not fbo:
        return info
    try:
        target, attachment = GL.GL_DRAW_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT
        kind, name = ctypes.c_int(0), ctypes.c_int(0)
        GL.glGetFramebufferAttachmentParameteriv(target, attachment, GL.GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE, kind)
        GL.glGetFramebufferAttachmentParameteriv(target, attachment, GL.GL_FRAMEBUFFER_ATTACHMENT_OBJECT_NAME, name)
        if kind.value != GL.GL_RENDERBUFFER:
            info['depth_attachment'] = f'type {kind.value:#x}'
            return info
        previous = _get_int(GL.GL_RENDERBUFFER_BINDING)
        GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, name.value)
        found = []
        for parameter in (GL.GL_RENDERBUFFER_WIDTH, GL.GL_RENDERBUFFER_HEIGHT, GL.GL_RENDERBUFFER_INTERNAL_FORMAT):
            value = ctypes.c_int(0)
            GL.glGetRenderbufferParameteriv(GL.GL_RENDERBUFFER, parameter, value)
            found.append(value.value)
        GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, previous)
        info.update(depth_attachment='renderbuffer', size=(found[0], found[1]), depth_format=found[2])
    except (GL.GLError, TypeError, ValueError, ctypes.ArgumentError) as err:
        info['depth_attachment'] = f'unknown: {_short(err)}'
    return info


def _expected_cube(matrix, viewport, shape) -> tuple:
    """Trace the cube on the CPU. Returns (hit mask, distance, ray starts, ray directions), bottom row first."""
    import numpy as np
    inverse = np.linalg.inv(matrix)
    x, y = _ndc(viewport, shape)
    ends = []
    for z in (-1.0, 0.0):
        points = np.stack([x, y, np.full_like(x, z), np.ones_like(x)], axis=-1) @ inverse.T
        ends.append(points[..., :3] / points[..., 3:])
    near = ends[0]
    direction = ends[1] - near
    direction /= np.linalg.norm(direction, axis=-1, keepdims=True)
    with np.errstate(divide='ignore', invalid='ignore'):
        one, two = (-CUBE_HALF - near) / direction, (CUBE_HALF - near) / direction
    enter, leave = np.minimum(one, two).max(axis=-1), np.maximum(one, two).min(axis=-1)
    inside = (np.abs(x) <= 1.0) & (np.abs(y) <= 1.0)
    return inside & (enter < leave) & (enter > 0.0), enter, near, direction


def _get_int(name: int) -> int:
    """Read one integer of OpenGL state, whatever shape this PyOpenGL version returns it in."""
    return _get_ints(name)[0]


def _get_ints(name: int) -> list[int]:
    """Read OpenGL integer state as a list."""
    import numpy as np
    from OpenGL import GL
    return [int(value) for value in np.ravel(GL.glGetIntegerv(name))]


def _make_march(device, grid: int) -> Callable:
    """Build the sphere of density and return ``march(depth, out, matrix, viewport)``, which draws it."""
    import numpy as np
    import warp as wp

    @wp.kernel
    def fill(density: wp.array3d(dtype=wp.float32)):
        i, j, k = wp.tid()
        n = float(density.shape[0])
        p = (wp.vec3(float(i), float(j), float(k)) + wp.vec3(0.5, 0.5, 0.5)) * (2.0 / n) - wp.vec3(1.0, 1.0, 1.0)
        density[i, j, k] = 1.0 - wp.smoothstep(0.85, 0.97, wp.length(p))

    @wp.func
    def unproject(inverse: wp.mat44d, x: wp.float64, y: wp.float64, z: wp.float64):
        p = inverse @ wp.vec4d(x, y, z, wp.float64(1.0))
        return wp.vec3d(p[0] / p[3], p[1] / p[3], p[2] / p[3])

    @wp.func
    def cell(density: wp.array3d(dtype=wp.float32), i: int, j: int, k: int):
        n = density.shape[0]
        if i < 0 or j < 0 or k < 0 or i >= n or j >= n or k >= n:
            return 0.0
        return density[i, j, k]

    @wp.func
    def sample(density: wp.array3d(dtype=wp.float32), p: wp.vec3):
        i, j, k = int(wp.floor(p[0])), int(wp.floor(p[1])), int(wp.floor(p[2]))
        u, v, w = p[0] - float(i), p[1] - float(j), p[2] - float(k)
        a = wp.lerp(wp.lerp(cell(density, i, j, k), cell(density, i + 1, j, k), u),
                    wp.lerp(cell(density, i, j + 1, k), cell(density, i + 1, j + 1, k), u), v)
        b = wp.lerp(wp.lerp(cell(density, i, j, k + 1), cell(density, i + 1, j, k + 1), u),
                    wp.lerp(cell(density, i, j + 1, k + 1), cell(density, i + 1, j + 1, k + 1), u), v)
        return wp.lerp(a, b, w)

    @wp.kernel
    def raymarch(density: wp.array3d(dtype=wp.float32), depth: wp.array2d(dtype=wp.float32), inverse: wp.mat44d,
                 viewport: wp.vec4, center: wp.vec3, radius: float, out: wp.array2d(dtype=wp.vec4)):
        row, column = wp.tid()
        out[row, column] = wp.vec4(0.0, 0.0, 0.0, 0.0)
        x = 2.0 * (float(column) + 0.5 - viewport[0]) / viewport[2] - 1.0
        y = 2.0 * (float(row) + 0.5 - viewport[1]) / viewport[3] - 1.0
        if wp.abs(x) > 1.0 or wp.abs(y) > 1.0:
            return
        # Doubles, because the viewer's near and far planes are about 0.001 and 100.
        xd, yd = wp.float64(x), wp.float64(y)
        start = unproject(inverse, xd, yd, wp.float64(-1.0))
        ray = wp.normalize(unproject(inverse, xd, yd, wp.float64(0.0)) - start)
        d = depth[row, column]
        limit = 1.0e6
        if d < 1.0:
            limit = float(wp.length(unproject(inverse, xd, yd, wp.float64(d) * wp.float64(2.0) - wp.float64(1.0))
                                    - start))
        origin = wp.vec3(float(start[0]), float(start[1]), float(start[2])) - center
        direction = wp.vec3(float(ray[0]), float(ray[1]), float(ray[2]))
        t0, t1 = 0.0, limit
        for axis in range(3):
            if wp.abs(direction[axis]) < 1.0e-8:
                if wp.abs(origin[axis]) > radius:
                    return
            else:
                a = (-radius - origin[axis]) / direction[axis]
                b = (radius - origin[axis]) / direction[axis]
                t0 = wp.max(t0, wp.min(a, b))
                t1 = wp.min(t1, wp.max(a, b))
        if t0 >= t1:
            return
        n = float(density.shape[0])
        step = 2.0 * radius / n  # one sample per voxel
        to_cells = n / (2.0 * radius)
        t = float(t0 + 0.5 * step)  # float() makes a variable that Warp lets a loop change
        through = float(1.0)
        while t < t1 and through > 0.005:
            p = (origin + direction * t + wp.vec3(radius, radius, radius)) * to_cells - wp.vec3(0.5, 0.5, 0.5)
            through *= wp.exp(-2.5 * sample(density, p) * step)
            t += step
        alpha = 1.0 - through
        out[row, column] = wp.vec4(1.0 * alpha, 0.45 * alpha, 0.1 * alpha, alpha)

    density = wp.zeros((grid, grid, grid), dtype=wp.float32, device=device)
    wp.launch(fill, dim=density.shape, inputs=[density], device=device)

    def march(depth, out, matrix, viewport) -> None:
        inverse = wp.mat44d(*[float(value) for value in np.linalg.inv(matrix).ravel()])
        wp.launch(raymarch, dim=out.shape, device=device,
                  inputs=[density, depth, inverse, wp.vec4(*[float(value) for value in viewport]),
                          wp.vec3(*SPHERE_CENTER), SPHERE_RADIUS, out])

    return march


def _make_solver(device, n: int) -> tuple[Callable, Callable]:
    """Allocate the stand-in solver. Returns (advect, pressure); pressure returns (iterations, relative residual)."""
    import warp as wp
    from warp.optim.linear import LinearOperator, cg

    @wp.kernel
    def fill(velocity: wp.array3d(dtype=wp.vec3), scalars: wp.array3d(dtype=wp.vec3), rhs: wp.array(dtype=float)):
        i, j, k = wp.tid()
        size = float(velocity.shape[0])
        p = wp.vec3(float(i), float(j), float(k)) / size - wp.vec3(0.5, 0.5, 0.5)
        velocity[i, j, k] = wp.vec3(-p[1], p[0], 0.2 * wp.sin(12.0 * p[0])) * 6.0  # up to about 4 cells a step
        smoke = wp.exp(-40.0 * wp.length_sq(p))
        scalars[i, j, k] = wp.vec3(smoke, 0.5 * smoke, 0.25 * smoke)
        # Air squeezed below and stretched above, the broad shape that makes plain CG work hard.
        rhs[(i * velocity.shape[1] + j) * velocity.shape[2] + k] = (
            wp.exp(-60.0 * wp.length_sq(p + wp.vec3(0.0, 0.0, 0.15)))
            - wp.exp(-60.0 * wp.length_sq(p - wp.vec3(0.0, 0.0, 0.15))))

    @wp.kernel
    def advect_kernel(velocity: wp.array3d(dtype=wp.vec3), scalars: wp.array3d(dtype=wp.vec3),
                      velocity_out: wp.array3d(dtype=wp.vec3), scalars_out: wp.array3d(dtype=wp.vec3)):
        i, j, k = wp.tid()
        top = float(velocity.shape[0]) - 1.001
        p = wp.vec3(float(i), float(j), float(k)) - velocity[i, j, k]
        x, y, z = wp.clamp(p[0], 0.0, top), wp.clamp(p[1], 0.0, top), wp.clamp(p[2], 0.0, top)
        a, b, c = int(x), int(y), int(z)
        u, v, w = x - float(a), y - float(b), z - float(c)
        new_velocity = wp.vec3(0.0, 0.0, 0.0)
        new_scalars = wp.vec3(0.0, 0.0, 0.0)
        for corner in range(8):
            di, dj, dk = corner & 1, (corner >> 1) & 1, (corner >> 2) & 1
            weight = (wp.where(di == 1, u, 1.0 - u) * wp.where(dj == 1, v, 1.0 - v)
                      * wp.where(dk == 1, w, 1.0 - w))
            new_velocity += weight * velocity[a + di, b + dj, c + dk]
            new_scalars += weight * scalars[a + di, b + dj, c + dk]
        velocity_out[i, j, k] = new_velocity
        scalars_out[i, j, k] = new_scalars

    @wp.kernel
    def laplacian(size: int, x: wp.array(dtype=float), y: wp.array(dtype=float), z: wp.array(dtype=float),
                  alpha: float, beta: float):
        i, j, k = wp.tid()
        cell = (i * size + j) * size + k
        total = 6.0 * x[cell]  # pressure is zero outside, so the matrix is positive definite
        if i > 0:
            total -= x[cell - size * size]
        if i < size - 1:
            total -= x[cell + size * size]
        if j > 0:
            total -= x[cell - size]
        if j < size - 1:
            total -= x[cell + size]
        if k > 0:
            total -= x[cell - 1]
        if k < size - 1:
            total -= x[cell + 1]
        result = alpha * total
        if beta != 0.0:
            result += beta * y[cell]
        z[cell] = result

    shape, cells = (n, n, n), n ** 3
    fields = [wp.zeros(shape, dtype=wp.vec3, device=device) for _ in range(4)]
    rhs = wp.zeros(cells, dtype=float, device=device)
    pressure_field = wp.zeros(cells, dtype=float, device=device)
    wp.launch(fill, dim=shape, inputs=[fields[0], fields[1], rhs], device=device)
    rhs_norm = float((rhs.numpy().astype('f8') ** 2).sum() ** 0.5)

    def matvec(x, y, z, alpha, beta) -> None:
        wp.launch(laplacian, dim=shape, inputs=[n, x, y, z, float(alpha), float(beta)], device=device)

    # Zero tolerance and one check at the end: always the full 40 iterations, with no readback in between.
    solve = cg(LinearOperator((cells, cells), wp.float32, device, matvec), rhs, pressure_field, tol=0.0, atol=0.0,
               maxiter=CG_ITERATIONS, check_every=CG_ITERATIONS, run=False)

    def advect() -> None:
        wp.launch(advect_kernel, dim=shape, inputs=fields, device=device)
        fields[:] = [fields[2], fields[3], fields[0], fields[1]]

    def pressure() -> tuple[int, float]:
        pressure_field.zero_()
        iterations, residual, _ = solve()
        return int(iterations), float(residual) / rhs_norm

    return advect, pressure


def _ndc(viewport, shape) -> tuple:
    """Return the x and y clip-space positions of every pixel centre, bottom row first."""
    import numpy as np
    rows, columns = np.mgrid[0:shape[0], 0:shape[1]].astype(np.float64)
    return (2.0 * (columns + 0.5 - viewport[0]) / viewport[2] - 1.0,
            2.0 * (rows + 0.5 - viewport[1]) / viewport[3] - 1.0)


def _open_viewport(overlay_box: dict, report: Report):
    """Show the repo's viewport with a cube at the origin, and put the overlay where the axis is drawn."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
    from PySide6 import QtWidgets
    from pxr import Usd, UsdGeom
    from deda.core.viewer import _usd_viewer

    report.values['usd_version'] = '.'.join(str(part) for part in Usd.GetVersion())
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(['gpu_sim_viewport'])

    def draw_axis(view, view_projection) -> None:
        try:
            overlay_box['calls'] = overlay_box.get('calls', 0) + 1
            if overlay_box.get('overlay'):
                overlay_box['overlay'].paint(view_projection)
        except Exception as err:  # raising into usdview would only print it
            overlay_box['error'] = err
            overlay_box['traceback'] = traceback.format_exc()

    _usd_viewer._StageView.DrawAxis = draw_axis
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    cube = UsdGeom.Cube.Define(stage, '/cube')
    cube.CreateDisplayColorAttr([(0.25, 0.45, 0.75)])
    widget = _usd_viewer.UsdViewWidget(stage=stage)
    widget.setWindowTitle('GPU sim spike (closes by itself)')
    widget.resize(*WINDOW_SIZE)
    widget.show()
    app.processEvents()
    camera = widget.viewSettings.freeCamera
    camera.rotTheta, camera.rotPhi = 25.0, 15.0
    widget.stage_view.updateView(resetCam=True, forceComputeBBox=True, frameFit=1.6)
    app.processEvents()
    return app, widget


def _paint(app, view, box: dict, count: int) -> None:
    """Make the viewport draw a number of times.

    Raises:
        RuntimeError: If usdview never reaches DrawAxis, or the overlay failed.
    """
    for _ in range(count):
        box.pop('error', None)
        before = box.get('calls', 0)
        view.update()
        app.processEvents()
        if box.get('calls', 0) == before:  # covered or minimised windows are not painted; this always draws
            view.grabFramebuffer()
        if box.get('calls', 0) == before:
            raise RuntimeError('the viewport did not call DrawAxis. Is there an OpenGL display?')
        if box.get('error'):
            sys.stderr.write(box['traceback'])
            raise RuntimeError(_short(box['error']))


def _plain(value):
    """Make a value safe for strict JSON: numpy and other types become plain ones, and NaN and infinity null."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if hasattr(value, 'item'):
        return _plain(value.item())
    if isinstance(value, float):
        return round(value, 9) if math.isfinite(value) else None
    return str(value)


def _record_peak(report: Report, device, worker: str) -> None:
    """Record the most GPU memory Warp held, and how much of the card is in use by everything."""
    if device is None or not device.is_cuda:
        return
    import warp as wp
    report.values[f'gpu_used_by_everything_gb_{worker}'] = (device.total_memory - device.free_memory) / 1e9
    report.values[f'warp_peak_gb_{worker}'] = wp.get_mempool_used_mem_high(device) / 1e9


def _record_time(report: Report, name: str, milliseconds: list[float], actual: int, unit: str = 'grid') -> None:
    """Record a median, away from the real keys if it came from the CPU."""
    median = statistics.median(milliseconds)
    if report.values.get('cpu_run'):
        # One dict key per timing, so that merging the children's results cannot drop any.
        report.values[f'cpu_timings.{name}'] = {'median_ms': median, unit: actual, 'samples': len(milliseconds)}
    else:
        report.values[name] = median
        report.values[f'{name}_samples'] = len(milliseconds)


def _restore_gl_state(saved: dict) -> None:
    """Put back everything that _save_gl_state read."""
    from OpenGL import GL
    GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, saved['read_fbo'])
    GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, saved['draw_fbo'])
    GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, saved['renderbuffer'])
    GL.glUseProgram(saved['program'])
    GL.glBindVertexArray(saved['vao'])
    GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, saved['pack_buffer'])
    GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, saved['unpack_buffer'])
    GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, saved['pack_alignment'])
    GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, saved['unpack_alignment'])
    GL.glActiveTexture(GL.GL_TEXTURE0)
    GL.glBindTexture(GL.GL_TEXTURE_2D, saved['texture_0'])
    GL.glActiveTexture(saved['active_texture'])
    GL.glViewport(*saved['viewport'])
    GL.glDepthMask(saved['depth_mask'])
    GL.glBlendEquationSeparate(*saved['blend_equation'])
    GL.glBlendFuncSeparate(*saved['blend_function'])
    for name, enabled in saved['enabled'].items():
        (GL.glEnable if enabled else GL.glDisable)(name)


def _run_child(worker: str, out: Path, allow_cpu: bool, limit: float, errors: dict) -> dict:
    """Run one group of probes in its own process and return what it managed to save."""
    print(f'--- {worker} (at most {limit:.0f} s) ---', file=sys.stderr, flush=True)
    command = [sys.executable, str(Path(__file__).resolve()), '--worker', worker, '--out', str(out),
               '--limit', str(limit + 10.0)]
    if allow_cpu:
        command.append('--allow-cpu')
    failure = None
    try:
        code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=sys.stderr, timeout=limit,
                              check=False).returncode
        if code:
            failure = f'exited with code {code}'
    except subprocess.TimeoutExpired:
        failure = f'stopped after {limit:.0f} s'
    except OSError as err:
        failure = _short(err)
    try:
        data = json.loads(out.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
        failure = failure or 'left no results'
    if failure:
        errors[worker] = f'{failure}, during the probe "{data.get("stage", "start")}"'
    return data


def _save_gl_state() -> dict:
    """Read all the OpenGL state that the overlay changes."""
    from OpenGL import GL
    active = _get_int(GL.GL_ACTIVE_TEXTURE)
    GL.glActiveTexture(GL.GL_TEXTURE0)
    texture_0 = _get_int(GL.GL_TEXTURE_BINDING_2D)
    GL.glActiveTexture(active)
    return {
        'active_texture': active,
        'texture_0': texture_0,
        'draw_fbo': _get_int(GL.GL_DRAW_FRAMEBUFFER_BINDING),
        'read_fbo': _get_int(GL.GL_READ_FRAMEBUFFER_BINDING),
        'renderbuffer': _get_int(GL.GL_RENDERBUFFER_BINDING),
        'program': _get_int(GL.GL_CURRENT_PROGRAM),
        'vao': _get_int(GL.GL_VERTEX_ARRAY_BINDING),
        'pack_buffer': _get_int(GL.GL_PIXEL_PACK_BUFFER_BINDING),
        'unpack_buffer': _get_int(GL.GL_PIXEL_UNPACK_BUFFER_BINDING),
        'pack_alignment': _get_int(GL.GL_PACK_ALIGNMENT),
        'unpack_alignment': _get_int(GL.GL_UNPACK_ALIGNMENT),
        'viewport': _get_ints(GL.GL_VIEWPORT),
        'depth_mask': bool(_get_int(GL.GL_DEPTH_WRITEMASK)),
        'blend_equation': [_get_int(GL.GL_BLEND_EQUATION_RGB), _get_int(GL.GL_BLEND_EQUATION_ALPHA)],
        'blend_function': [_get_int(GL.GL_BLEND_SRC_RGB), _get_int(GL.GL_BLEND_DST_RGB),
                           _get_int(GL.GL_BLEND_SRC_ALPHA), _get_int(GL.GL_BLEND_DST_ALPHA)],
        'enabled': {name: bool(GL.glIsEnabled(name)) for name in (
            GL.GL_BLEND, GL.GL_DEPTH_TEST, GL.GL_CULL_FACE, GL.GL_SCISSOR_TEST, GL.GL_STENCIL_TEST,
            GL.GL_FRAMEBUFFER_SRGB, GL.GL_POLYGON_SMOOTH, GL.GL_SAMPLE_ALPHA_TO_COVERAGE)},
    }


def _save_picture(view, report: Report) -> None:
    """Save what the viewport shows, overlay included."""
    from PySide6 import QtGui
    image = view.grabFramebuffer().convertToFormat(QtGui.QImage.Format.Format_RGB32)
    if image.isNull() or not image.save('spike.png'):
        raise RuntimeError('could not save spike.png')
    report.values['picture'] = str(Path('spike.png').resolve())


def _short(err: BaseException) -> str:
    """Return an exception as one readable line."""
    if hasattr(err, 'err') and hasattr(err, 'baseOperation'):  # GLError's own text is a page long
        return f'GLError {err.err} in {getattr(err.baseOperation, "__name__", err.baseOperation)}'
    return ' '.join(f'{type(err).__name__}: {err}'.split())[:500]


def _solver_probes(report: Report, device, size: int) -> None:
    """Time the stand-in solver at one grid size."""
    if device is None:
        return
    n = size if device.is_cuda else size // 8
    report.probe(f'solver_{size}', _time_solver, report, device, size, n)
    report.probe(f'memory_{size}', _record_peak, report, device, f'solver{size}')


def _time_solver(report: Report, device, size: int, n: int) -> None:
    """Time 100 steps, after two that compile the kernels and record the solver's graph."""
    import warp as wp
    advect, pressure = _make_solver(device, n)
    for _ in range(2):
        advect()
        iterations, residual = pressure()
    wp.synchronize_device(device)
    steps, pressures = [], []
    loop_start = time.perf_counter()
    for _ in range(SOLVER_STEPS):
        start = time.perf_counter()
        advect()
        wp.synchronize_device(device)
        middle = time.perf_counter()
        iterations, residual = pressure()
        wp.synchronize_device(device)
        end = time.perf_counter()
        steps.append((end - start) * 1000.0)
        pressures.append((end - middle) * 1000.0)
        if end - loop_start > SOLVER_LOOP_SECONDS:
            break
    _record_time(report, f'ms_step_{size}', steps, n)
    _record_time(report, f'ms_pressure_{size}', pressures, n)
    report.values[f'cg_iterations_{size}'] = iterations
    report.values[f'cg_relative_residual_{size}'] = residual
    if iterations != CG_ITERATIONS:
        raise RuntimeError(f'CG ran {iterations} iterations, not {CG_ITERATIONS}, so its time is not comparable')


def _viewport_probes(report: Report, device) -> None:
    """Everything that needs the window: depth, buffer sharing, the picture, and the raymarch time."""
    grid = 128 if device is None or device.is_cuda else 32
    march = report.probe('volume', _make_march, device, grid) if device is not None else None
    box = {}
    opened = report.probe('viewport', _open_viewport, box, report)
    if opened is None:
        return
    app, widget = opened
    view = widget.stage_view

    def describe() -> None:
        from OpenGL import GL
        _paint(app, view, box, 2)  # without the overlay, so that the first frame is not its problem
        view.makeCurrent()
        report.values['gl_renderer'] = GL.glGetString(GL.GL_RENDERER).decode(errors='replace')
        report.values['gl_version'] = GL.glGetString(GL.GL_VERSION).decode(errors='replace')
        view.doneCurrent()

    report.probe('opengl', describe)

    # Depth alone first, so that a Warp failure cannot be mistaken for a depth failure.
    overlay = box['overlay'] = Overlay(report, None, device)
    if box.get('calls'):
        report.values['depth_blit_ok'] = False  # tested from here on
        report.probe('depth_blit', _paint, app, view, box, 2)
        if 'depth_blit' not in report.errors:
            report.probe('depth', _analyse_depth, overlay, report)

    if march and box.get('calls'):
        overlay.march = march
        if not report.values['depth_blit_ok']:
            overlay.fake_depth = True
            report.values['raymarch_used_fake_depth'] = True
            report.errors['raymarch_used_fake_depth'] = (
                'the scene\'s depth was unusable, so the sharing, overlay and raymarch probes used a depth of all 1.0. '
                'The cube hides nothing in the picture, and the times leave out reading the depth')

        def copy() -> bool:
            _paint(app, view, box, 2)
            overlay.times['copy'].clear()
            _paint(app, view, box, PAINTS_PER_MODE)
            _record_time(report, 'ms_overlay_copy', overlay.times['copy'], grid)
            return True

        def share() -> None:
            overlay.mode = 'interop'
            _paint(app, view, box, 2)  # registers and compiles
            overlay.times['interop'].clear()
            _paint(app, view, box, PAINTS_PER_MODE)
            _record_time(report, 'ms_overlay_interop', overlay.times['interop'], grid)
            overlay.verify = True
            _paint(app, view, box, 1)
            shared = overlay.image
            overlay.verify, overlay.mode = False, 'copy'
            _paint(app, view, box, 1)
            difference = float(abs(shared - overlay.image).max())
            report.values['interop_max_difference'] = difference
            if difference > 1e-3 or not shared.any():
                raise RuntimeError(f'the shared buffer held the wrong image (difference {difference:.4f})')
            report.values['gl_interop_ok'] = True

        # The copy goes first: if it works, a failure while sharing can only be the sharing.
        copied = report.probe('overlay', copy)
        report.probe('gl_interop', share)
        overlay.verify, overlay.mode = False, 'copy'
        if 'gl_interop' in report.errors:
            if not device.is_cuda:
                report.errors['gl_interop'] = f'not tested: no CUDA device ({report.errors["gl_interop"]})'
            elif copied or overlay.register_failed:
                report.values['gl_interop_ok'] = False
            else:
                report.errors['gl_interop'] = f'not tested: the overlay itself failed ({report.errors["gl_interop"]})'
        if copied and not overlay.fake_depth:
            report.probe('composite', _analyse_picture, overlay, march, device, report)
        if overlay.depth is not None:
            report.probe('raymarch', _time_raymarch, overlay, march, device, grid, report)
    else:
        report.errors['gl_interop'] = 'not tested: ' + (
            'Warp or its test volume was not available' if box.get('calls') else 'the viewport drew nothing')

    report.probe('picture', _save_picture, view, report)
    report.probe('memory_viewport', _record_peak, report, device, 'viewport')

    def tear_down() -> None:
        view.makeCurrent()
        overlay.close()
        box.clear()
        view.doneCurrent()
        widget.close()
        app.processEvents()

    report.probe('teardown', tear_down)


def _time_raymarch(overlay: Overlay, march: Callable, device, grid: int, report: Report) -> None:
    """Time the raymarch alone at the window's full resolution, with the depth the overlay used."""
    import warp as wp
    depth = wp.array(overlay.depth, dtype=wp.float32, device=device)
    out = wp.empty(overlay.depth.shape, dtype=wp.vec4, device=device)
    times = []
    for index in range(33):
        wp.synchronize_device(device)
        start = time.perf_counter()
        march(depth, out, overlay.matrix, overlay.viewport)
        wp.synchronize_device(device)
        if index >= 3:
            times.append((time.perf_counter() - start) * 1000.0)
    _record_time(report, 'ms_raymarch_128', times, grid)


if __name__ == '__main__':
    sys.exit(main())
