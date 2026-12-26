"""Render FPV frames without blocking the simulator's UDP event loop."""
import multiprocessing as mp
import os
import time
from collections import deque
from fractions import Fraction

import av
import cv2
import glfw
import mujoco
import numpy as np


def open_rtp(destination, hardware):
    suffix = f"&rtcpport={destination[1]}" if destination[3] else ""
    output = av.open(f"rtp://{destination[0]}:{destination[1]}?pkt_size=1200{suffix}",
                     "w", format="rtp",
                     options={"ssrc":str(destination[2]), "payload_type":"96"})
    try:
        track = output.add_stream("h264_mf" if hardware else "libx264", rate=20)
        track.width, track.height = 800, 650
        track.pix_fmt = "nv12" if hardware else "yuv420p"
        track.bit_rate = 2500000
        track.codec_context.gop_size = 20
        track.codec_context.max_b_frames = 0
        if hardware:
            track.options = {"hw_encoding":"1", "scenario":"live_streaming",
                             "rate_control":"ld_vbr"}
        else:
            track.codec_context.thread_count = 1
            track.options = {"preset":"ultrafast", "tune":"zerolatency",
                             "x264-params":"repeat-headers=1:keyint=20:scenecut=0"}
        output.start_encoding()
        return output, track
    except Exception:
        output.close()
        raise


def camera_process(model_path, distance, address, base_port, seconds, viewer, connection):
    renderer = None
    window = None
    context = None
    output = None
    track = None
    current_destination = None
    last_request = 0.
    frames = 0
    last_field_draw = 0.
    profile = os.environ.get("ROKI_CAMERA_PROFILE") == "1"
    timings = [0., 0., 0., 0.]
    samples = 0
    try:
        model = mujoco.MjModel.from_binary_path(model_path)
        data = mujoco.MjData(model)
        keys = []
        if viewer and glfw.init():
            window = glfw.create_window(1000, 720, "Roki Football | 3 vs 3", None, None)
        if viewer and not window:
            print("Camera viewer OpenGL unavailable:", glfw.get_error(), flush=True)
        if window:
            glfw.make_context_current(window)
            glfw.swap_interval(0)
            context = mujoco.MjrContext(model, mujoco.mjtFontScale.mjFONTSCALE_150)
            scene = mujoco.MjvScene(model, maxgeom=6000)
            field_options = mujoco.MjvOption()
            camera = mujoco.MjvCamera()
            camera.lookat[:] = (0, 0, .15)
            camera.azimuth, camera.elevation, camera.distance = 100, -42, distance
            glfw.set_key_callback(window, lambda _, key, __, event, ___: keys.append(key)
                                  if event == glfw.PRESS else None)
        renderer = mujoco.Renderer(model, height=650, width=800)
        options = mujoco.MjvOption()
        options.geomgroup[5] = 0
        while True:
            if window:
                glfw.poll_events()
            if output is not None and time.monotonic() - last_request > 2:
                # Release scarce hardware encoder sessions when the viewer leaves.
                output.close()
                output = track = current_destination = None
            if not connection.poll(.01):
                continue
            request = connection.recv()
            if request is None:
                break
            prefix, destination, qpos, qvel, act, ctrl, mocap_pos, mocap_quat, sim_time, score = request
            try:
                started = time.perf_counter()
                if destination:
                    last_request = started
                if destination and destination != current_destination:
                    if output is not None:
                        output.close()
                    output = track = current_destination = None
                    try:
                        output, track = open_rtp(destination, hardware=True)
                        print("CAMERA ENCODER", os.getpid(), "GPU", flush=True)
                    except Exception as exc:
                        print("CAMERA ENCODER", os.getpid(), "CPU fallback:", exc, flush=True)
                        output, track = open_rtp(destination, hardware=False)
                    current_destination = destination
                    frames = 0
                data.qpos[:] = qpos
                data.qvel[:] = qvel
                data.act[:] = act
                data.ctrl[:] = ctrl
                data.mocap_pos[:] = mocap_pos
                data.mocap_quat[:] = mocap_quat
                data.time = sim_time
                mujoco.mj_forward(model, data)
                forwarded = time.perf_counter()
                encoded_frames = None
                if prefix is not None:
                    head = model.body(prefix + "head_1").id
                    hidden = np.flatnonzero(model.geom_bodyid == head)
                    groups = model.geom_group[hidden].copy()
                    try:
                        model.geom_group[hidden] = 5
                        renderer.update_scene(data, camera=prefix + "sim_head_camera", scene_option=options)
                    finally:
                        model.geom_group[hidden] = groups
                    pixels = cv2.cvtColor(renderer.render(), cv2.COLOR_RGB2BGR)
                    rendered = time.perf_counter()
                    frame = av.VideoFrame.from_ndarray(pixels, format="bgr24")
                    frame.pts, frame.time_base = frames, Fraction(1, 20)
                    for packet in track.encode(frame):
                        output.mux(packet)
                    frames += 1
                    encoded_frames = frames
                    encoded = time.perf_counter()
                    if profile:
                        timings[0] += forwarded - started
                        timings[1] += rendered - forwarded
                        timings[2] += encoded - rendered
                        samples += 1
                        if samples == 40:
                            print("CAMERA PROFILE", os.getpid(),
                                  "forward/render/encode", [round(t/samples*1000, 1) for t in timings[:3]],
                                  flush=True)
                            timings = [0., 0., 0., 0.]
                            samples = 0
                if window and not glfw.window_should_close(window) and (
                    prefix is None or time.monotonic() - last_field_draw >= .1
                ):
                    glfw.make_context_current(window)
                    rect = mujoco.MjrRect(0, 0, *glfw.get_framebuffer_size(window))
                    mujoco.mjv_updateScene(model, data, field_options, None, camera,
                                          mujoco.mjtCatBit.mjCAT_ALL, scene)
                    mujoco.mjr_render(rect, scene, context)
                    mujoco.mjr_overlay(mujoco.mjtFont.mjFONT_NORMAL, mujoco.mjtGridPos.mjGRID_TOPLEFT,
                                       rect, f"Home {score[0]} - {score[1]} Away    {int(data.time)} / {int(seconds)} s\n"
                                       + ("TIME UP - press R to restart\n" if data.time >= seconds else "")
                                       + f"{address}:{base_port}-{base_port+5} UDP\n"
                                       "R: restart   Esc: close", "", context)
                    glfw.swap_buffers(window)
                    last_field_draw = time.monotonic()
                connection.send((True, encoded_frames, keys[:],
                                 bool(window and glfw.window_should_close(window))))
                keys.clear()
            except Exception as exc:
                connection.send((False, str(exc), keys[:], False))
                keys.clear()
    finally:
        if output is not None:
            output.close()
        if renderer is not None:
            renderer.close()
        if context is not None:
            glfw.make_context_current(window)
            context.free()
        if window:
            glfw.destroy_window(window)
        if viewer:
            glfw.terminate()
        connection.close()


class CameraWorker:
    def __init__(self, match, model_path, address, base_port, seconds, viewer=False):
        self.match = match
        self.viewer = viewer
        self.connection, child = mp.get_context("spawn").Pipe()
        self.process = mp.get_context("spawn").Process(
            target=camera_process,
            args=(model_path, match.settings["viewer"]["distance_m"], address, base_port,
                  seconds, viewer, child),
            daemon=True)
        self.process.start()
        child.close()
        self.owner = None
        self.queue = deque()
        self.keys = []
        self.closed = False
        self.next_preview = 0.

    def request(self, owner, prefix, destination=None):
        if not self.process.is_alive():
            return False
        self.queue.append((owner, prefix, destination))
        try:
            self._dispatch_next()
        except (BrokenPipeError, EOFError, OSError):
            self.queue.clear()
            self.owner = None
            return False
        return True

    def _dispatch_next(self):
        if self.owner is not None or not self.queue:
            return
        owner, prefix, destination = self.queue.popleft()
        data = self.match.data
        snapshot = (prefix, destination, data.qpos.copy(), data.qvel.copy(), data.act.copy(),
                    data.ctrl.copy(), data.mocap_pos.copy(), data.mocap_quat.copy(), data.time,
                    tuple(self.match.score))
        self.connection.send(snapshot)
        self.owner = owner

    def take(self, owner):
        if self.owner is not owner:
            return None
        if not self.connection.poll():
            if self.process.is_alive():
                return None
            self.owner = None
            return RuntimeError("Camera process stopped")
        self.owner = None
        try:
            ok, payload, keys, closed = self.connection.recv()
            self.keys.extend(keys)
            self.closed |= closed
            self._dispatch_next()
            if not ok:
                return RuntimeError(payload)
            if payload is None:
                return True
            return payload
        except (EOFError, OSError) as exc:
            return RuntimeError(f"Camera process disconnected: {exc}")

    def tick(self):
        if not self.process.is_alive():
            raise RuntimeError("Camera and pitch renderer stopped")
        if self.owner is self:
            self.take(self)
        if self.viewer and self.owner is None and not self.queue and time.monotonic() >= self.next_preview:
            if self.request(self, None):
                self.next_preview = time.monotonic() + .2

    def close(self):
        try:
            self.connection.send(None)
        except (EOFError, OSError, BrokenPipeError):
            pass
        self.process.join(timeout=2)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=2)
        self.connection.close()
