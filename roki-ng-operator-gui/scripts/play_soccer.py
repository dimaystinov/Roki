"""Offline Roki2 football player. GLFW and physics share the main event loop."""
import argparse
import asyncio
import math
import os
import subprocess
import sys
from pathlib import Path

# The Windows embedded interpreter deliberately starts with an isolated path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
if sys.platform == "win32" and os.environ.get("ROKI_SOFTWARE_GL") == "1":
    import ctypes
    mesa = Path(sys.executable).parent / "mesa"
    dll_path = os.add_dll_directory(str(mesa))
    software_gl = ctypes.WinDLL(str(mesa / "opengl32.dll"))

import glfw
import mujoco
from sim_roki2 import GameAdapter, SETTINGS, SimpleFootball, World, load_settings, sim_parameters
from roki_ng.wire import Fault

WALKS = {glfw.KEY_W: 0., glfw.KEY_S: math.pi, glfw.KEY_A: math.pi/2, glfw.KEY_D: -math.pi/2}
TURNS = {glfw.KEY_Q: "turn_left", glfw.KEY_E: "turn_right"}


async def manual(game, key):
    if key in WALKS:
        await game._move("game.walk", {"kind": "omni", "distance_m": .1, "course": WALKS[key], "heading": (await game._imu())[0]})
    elif key in TURNS:
        await game._move("game.jump", {"direction": TURNS[key], "fraction": 1.})
    elif key == glfw.KEY_SPACE:
        await game._move("motion.kick", {"leg": "right", "power": 80, "offset": 0})
    elif key == glfw.KEY_G:
        await game._body_motion("motion.get_up", {})


async def match(window, mode, smoke):
    settings = load_settings(SETTINGS)
    p = sim_parameters(settings)
    world = World(settings=settings, parameters=p)
    game = GameAdapter(world, p)
    strategy = SimpleFootball(game, p, "center", 0)
    glfw.make_context_current(window)
    ctx = mujoco.MjrContext(world.model, mujoco.mjtFontScale.mjFONTSCALE_150)
    scene = mujoco.MjvScene(world.model, maxgeom=4000)
    camera, option = mujoco.MjvCamera(), mujoco.MjvOption()
    view = settings["viewer"]
    camera.azimuth, camera.elevation = view["azimuth_deg"], view["elevation_deg"]
    camera.distance, camera.lookat[:] = view["distance_m"], view["lookat_xyz"]
    action = None
    next_mode = None
    frames = 0
    completed = 0
    status = ""
    start_xy = world.data.qpos[:2].copy()
    ball = world.data.qpos[world.ball_qpos:world.ball_qpos+2]
    kick_start = None
    foot_contact = False
    def keypress(_, key, scancode, event, mods):
        nonlocal next_mode, action
        if event != glfw.PRESS:
            return
        if key == glfw.KEY_ESCAPE:
            glfw.set_window_should_close(window, True)
        elif key == glfw.KEY_R:
            next_mode = mode
        elif key == glfw.KEY_TAB:
            next_mode = "manual" if mode == "auto" else "auto"
        elif (mode == "manual" and action is None and not world.referee.goal
              and world.data.time < 300 and key in (*WALKS, *TURNS, glfw.KEY_SPACE, glfw.KEY_G)):
            action = asyncio.create_task(manual(game, key))
    glfw.set_key_callback(window, keypress)
    try:
        while next_mode is None and not glfw.window_should_close(window):
            glfw.poll_events()
            if action is not None and action.done():
                try:
                    action.result()
                    completed += 1
                    if smoke and mode == "manual" and completed <= 4:
                        action = None
                        if completed == 4:
                            kick_start = ball.copy()
                        keypress(window, glfw.KEY_W if completed < 4 else glfw.KEY_SPACE,
                                 0, glfw.PRESS, 0)
                        continue
                except Fault as exc:
                    status = str(exc)
                action = None
            finished = world.referee.goal or world.data.time >= 300
            if finished and action is not None:
                action.cancel()
                await asyncio.gather(action, return_exceptions=True)
                action = None
            if not finished:
                if mode == "auto" and action is None:
                    action = asyncio.create_task(game.play_step(strategy))
                if smoke and mode == "manual" and frames == 2:
                    keypress(window, glfw.KEY_W, 0, glfw.PRESS, 0)
                if not world.motion_lock.locked():
                    world.advance(.025)
            if smoke and world.kick_contact is not None and world.kick_contact.impulse.any():
                foot_contact = True
            glfw.make_context_current(window)
            rect = mujoco.MjrRect(0, 0, *glfw.get_framebuffer_size(window))
            mujoco.mjv_updateScene(world.model, world.data, option, None, camera,
                                   mujoco.mjtCatBit.mjCAT_ALL, scene)
            mujoco.mjr_render(rect, scene, ctx)
            phase = str(world.referee.goal or ("Time up" if finished else game.info["phase"] if mode == "auto" else "Manual"))
            help_text = "Tab: change mode   R: restart   Esc: quit"
            if mode == "manual":
                help_text = "WASD: walk   Q/E: turn   Space: kick   G: get up\n" + help_text
            mujoco.mjr_overlay(mujoco.mjtFont.mjFONT_NORMAL, mujoco.mjtGridPos.mjGRID_TOPLEFT,
                               rect, f"{phase}   {int(world.data.time)} / 300 s\n{help_text}\n{status}", "", ctx)
            glfw.swap_buffers(window)
            frames += 1
            if smoke and completed >= (5 if mode == "manual" else 1) and frames > 5:
                walked = math.dist(start_xy, world.data.qpos[:2])
                if walked < (.3 if mode == "manual" else .05):
                    raise RuntimeError(f"No physical approach: {walked:.3f} m")
                if mode == "manual":
                    travel = math.dist(kick_start, ball)
                    print(f"Manual: walked={walked:.3f} m foot_contact={foot_contact} ball_after_kick={travel:.3f} m", flush=True)
                    if not foot_contact or travel < .05:
                        raise RuntimeError("Kick failed to move the ball with the striking foot")
                print(f"PASS {mode}: {frames} rendered frames, phase={phase}", flush=True)
                return False
            if smoke and frames > 2400:
                raise RuntimeError(f"No completed {mode} action: {phase} {status}")
            await asyncio.sleep(.025)
    finally:
        if action is not None:
            action.cancel()
            await asyncio.gather(action, return_exceptions=True)
        glfw.make_context_current(window)
        ctx.free()
        world.renderer.close()
    return next_mode


async def run(mode, smoke):
    if not glfw.init():
        raise RuntimeError("GLFW could not open a display")
    try:
        window = glfw.create_window(1000, 720, "Roki Football | " + mode, None, None)
        if not window:
            if sys.platform == "win32" and os.environ.get("ROKI_SOFTWARE_GL") != "1":
                print("Retrying with bundled software OpenGL", flush=True)
                result = subprocess.run([sys.executable, "-I", "-B", *sys.argv],
                                        stdout=sys.stdout, stderr=sys.stderr,
                                        env={**os.environ, "ROKI_SOFTWARE_GL": "1",
                                             "GALLIUM_DRIVER": "llvmpipe"})
                raise SystemExit(result.returncode)
            raise RuntimeError("Could not create an OpenGL window")
        glfw.make_context_current(window)
        glfw.swap_interval(1)
        while mode:
            glfw.set_window_title(window, "Roki Football | " + mode)
            mode = await match(window, mode, smoke)
    finally:
        glfw.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("auto", "manual", "server"))
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if not args.smoke:
        from match_setup import setup
        setup(args.mode)
    else:
        asyncio.run(run(args.mode, args.smoke))
