"""One physical pitch, with one independent controller per active robot."""
import argparse
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from play_soccer import manual, WALKS, TURNS, glfw, mujoco, Fault
from watch_match import Match
from arena_control import PlayerPort
from arena_camera_process import CameraWorker

HOME = ("", "ally_keeper_", "ally_wing_")
AWAY = ("visitor_", "keeper_", "visitor_wing_")


def match_socket(ip, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((ip, port))
        if sys.platform == "win32":
            # Windows otherwise reports ICMP from a departed FPV client as
            # WSAECONNRESET and can stop the asyncio receive loop.
            import ctypes
            winsock = ctypes.WinDLL("ws2_32")
            ioctl = winsock.WSAIoctl
            ioctl.argtypes = [ctypes.c_size_t, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                              ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                              ctypes.c_void_p, ctypes.c_void_p]
            ioctl.restype = ctypes.c_int
            disabled = ctypes.c_ulong(0)
            returned = ctypes.c_ulong()
            if ioctl(sock.fileno(), 0x9800000C, ctypes.byref(disabled), ctypes.sizeof(disabled),
                     None, 0, ctypes.byref(returned), None, None):
                raise OSError("Unable to disable Windows UDP connection reset")
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise


def simplify_inter_robot_contacts(arena, roster):
    """Use one torso collider per robot instead of 87 mesh pairs per robot."""
    model = arena.model
    colliding = (model.geom_contype | model.geom_conaffinity) != 0
    roots = model.body_rootid[model.geom_bodyid]
    robot_roots = [model.body(prefix + "torso_1").id for prefix in roster]
    ball_root = model.body("soccer_ball").id
    detailed_bits = sum(1 << (3 + i) for i in range(len(roster)))
    other = colliding & ~np.isin(roots, robot_roots) & (roots != ball_root)
    model.geom_contype[other] = 2
    model.geom_conaffinity[other] = 1 | 4 | detailed_bits
    ball = colliding & (roots == ball_root)
    model.geom_contype[ball] = 4
    model.geom_conaffinity[ball] = 1 | 2 | detailed_bits
    for i, root in enumerate(robot_roots):
        ids = np.flatnonzero(colliding & (roots == root))
        bit = 1 << (3 + i)
        model.geom_contype[ids] = bit
        model.geom_conaffinity[ids] = bit | 2 | 4
        torso = [g for g in ids if model.geom_bodyid[g] == root]
        proxy = max(torso, key=lambda g: float(np.prod(model.geom_size[g])))
        model.geom_type[proxy] = mujoco.mjtGeom.mjGEOM_SPHERE
        model.geom_size[proxy] = (.11, 0, 0)
        model.geom_pos[proxy] = (0, 0, 0)
        model.geom_rgba[proxy, 3] = 0
        model.geom_group[proxy] = 5
        model.geom_contype[proxy] = 1
        model.geom_conaffinity[proxy] = 1 | 2 | 4
    qpos = arena.data.qpos.copy()
    qvel = arena.data.qvel.copy()
    act = arena.data.act.copy()
    ctrl = arena.data.ctrl.copy()
    mocap_pos = arena.data.mocap_pos.copy()
    mocap_quat = arena.data.mocap_quat.copy()
    mujoco.mj_setConst(model, arena.data)
    arena.data.qpos[:] = qpos
    arena.data.qvel[:] = qvel
    arena.data.act[:] = act
    arena.data.ctrl[:] = ctrl
    arena.data.mocap_pos[:] = mocap_pos
    arena.data.mocap_quat[:] = mocap_quat
    mujoco.mj_forward(model, arena.data)


def resume_after_goal(arena):
    """Keep live manual controls, physics time and camera subscriptions intact."""
    ref = arena.referee
    arena.score[0 if ref.goal == "goal_blue" else 1] += 1
    # Prefer the centre mark. Leave room for a fallen robot or a moving leg.
    points = [(x * .25, y * .25) for x in range(-5, 6) for y in range(-3, 4)]
    players = arena.data.xpos[list(ref.teams), :2]
    def clearance(point):
        return np.linalg.norm(players - point, axis=1).min()
    spot = next((p for p in sorted(points, key=lambda p:p[0]**2+p[1]**2)
                 if clearance(p) >= .48), None)
    if spot is None:
        spot = max(points, key=clearance)
    print(f"MATCH {arena.data.time:.2f} {ref.goal} score={arena.score} ball={spot}", flush=True)
    ref.ball.qpos[:] = [*spot, ref.radius, 1., 0., 0., 0.]
    ref.ball.qvel[:] = 0.
    start = arena.model.joint("soccer_ball_joint").dofadr.item()
    arena.data.qacc_warmstart[start:start+6] = 0.
    for world, *_ in arena.players:
        if world.kick_contact:
            world.kick_contact.completed = True
    arena.restart_xy = spot
    arena.ball_movement_logged = False
    ref.reset()
    mujoco.mj_forward(arena.model, arena.data)


async def play(window, args):
    roster = HOME[:args.home] + AWAY[:args.away]
    programs = dict(zip(roster, args.programs))
    arena = Match(roster=roster, programs=programs, spectators=args.field == "spectators",
                  field_style=args.field if args.field in ("large","stripes") else "solid")
    # A separate process owns the camera OpenGL context. The renderer can hold
    # Python's GIL for seconds on software GL, so a thread is not sufficient.
    arena.camera_worker = None
    arena.camera_workers = {}
    arena.score = [0, 0]
    camera_files = None
    if all(program == "manual" for program in programs.values()):
        simplify_inter_robot_contacts(arena, roster)
        camera_files = tempfile.TemporaryDirectory(prefix="roki-camera-")
        model_path = str(Path(camera_files.name) / "match.mjb")
        mujoco.mj_saveModel(arena.model, model_path)
        arena.renderer.close()
        arena.renderer = None
        try:
            for i, prefix in enumerate(roster):
                arena.camera_workers[prefix] = CameraWorker(
                    arena, model_path, args.ip, args.port, args.seconds, viewer=i == 0)
        except Exception:
            for worker in arena.camera_workers.values():
                worker.close()
            camera_files.cleanup()
            raise
        arena.camera_worker = arena.camera_workers[roster[0]]
        glfw.hide_window(window)
    glfw.make_context_current(window)
    ctx = None if arena.camera_worker else mujoco.MjrContext(arena.model, mujoco.mjtFontScale.mjFONTSCALE_150)
    scene = None if arena.camera_worker else mujoco.MjvScene(arena.model, maxgeom=6000)
    cam, opt = mujoco.MjvCamera(), mujoco.MjvOption()
    cam.lookat[:] = (0, 0, .15)
    cam.azimuth, cam.elevation, cam.distance = 100, -42, arena.settings["viewer"]["distance_m"]
    home = arena.players[0][1]
    by_prefix = {w.prefix:g for w,g,_,_ in arena.players}
    names = ("Home forward","Home keeper","Home wing","Away forward","Away keeper","Away wing")
    ports = []
    try:
        for i,prefix in enumerate(HOME+AWAY):
            if programs.get(prefix) == "manual":
                endpoint = PlayerPort(names[i],by_prefix[prefix])
                sock = match_socket(args.ip, args.port+i)
                try:
                    await asyncio.get_running_loop().create_datagram_endpoint(
                        lambda endpoint=endpoint:endpoint, sock=sock)
                except Exception:
                    sock.close()
                    raise
                ports.append(endpoint)
    except OSError:
        for endpoint in ports:
            await endpoint.close()
        if ctx is not None:
            ctx.free()
        for worker in arena.camera_workers.values():
            worker.close()
        if camera_files:
            camera_files.cleanup()
        if arena.renderer:
            arena.renderer.close()
        raise
    print("MATCH READY", args.home, args.away, list(programs.values()),
          [(endpoint.ip, endpoint.port) for endpoint in ports], flush=True)
    controlled = bool(ports)
    selected = 0
    pending = None
    restart = False
    status = ""
    next_draw = 0.
    software_gl = os.environ.get("ROKI_SOFTWARE_GL") == "1"
    def key(_, value, scancode, event, mods):
        nonlocal pending, restart, selected
        if event != glfw.PRESS:
            return
        if value == glfw.KEY_ESCAPE:
            glfw.set_window_should_close(window, True)
        elif value == glfw.KEY_TAB and controlled:
            selected = (selected+1) % len(ports)
        elif value == glfw.KEY_R:
            restart = True
        elif controlled and pending is None and not finished() and value in (*WALKS, *TURNS, glfw.KEY_SPACE, glfw.KEY_G):
            endpoint = ports[selected]
            if not endpoint.owner and not endpoint.busy:
                pending = asyncio.create_task(manual(endpoint.game, value))
                endpoint.task = pending
    def finished():
        return arena.referee.goal or arena.data.time >= args.seconds
    glfw.set_key_callback(window, key)
    tasks = [asyncio.create_task(arena.player(*player)) for player in arena.players
             if programs.get(player[0].prefix) != "manual"]
    profile = os.environ.get("ROKI_SERVER_PROFILE") == "1"
    profile_ticks = 0
    profile_times = [0., 0., 0.]
    try:
        while not restart and not glfw.window_should_close(window):
            tick_start = time.perf_counter()
            glfw.poll_events()
            if pending is not None and pending.done():
                try:
                    pending.result()
                except asyncio.CancelledError:
                    pass
                except Fault as exc:
                    status = str(exc)
                pending = None
            for endpoint in ports:
                endpoint.tick()
            if arena.camera_worker:
                for worker in arena.camera_workers.values():
                    worker.tick()
                for pressed in arena.camera_worker.keys:
                    key(None, pressed, 0, glfw.PRESS, 0)
                arena.camera_worker.keys.clear()
                if arena.camera_worker.closed:
                    glfw.set_window_should_close(window, True)
            before_advance = time.perf_counter()
            if not finished():
                arena.advance()
                if arena.referee.goal and arena.camera_worker and not args.check:
                    resume_after_goal(arena)
                if finished():
                    print(f"MATCH FINISHED {arena.data.time:.2f} {arena.referee.goal or 'time up'}", flush=True)
                    for endpoint in ports:
                        endpoint.time_up = True
                        endpoint.halt()
                for wake, future in arena.waiters:
                    if wake <= arena.data.time + 1e-8 and not future.done():
                        future.set_result(None)
                arena.waiters = [(t, f) for t, f in arena.waiters if not f.done()]
                for task in tasks:
                    if task.done():
                        task.result()
            after_advance = time.perf_counter()
            if profile:
                profile_times[0] += before_advance - tick_start
                profile_times[1] += after_advance - before_advance
                profile_ticks += 1
                if profile_ticks == 100:
                    print("SERVER PROFILE endpoint+camera/physics", [
                        round(t/profile_ticks*1000, 1) for t in profile_times[:2]
                    ], "sim_time", round(arena.data.time, 2), flush=True)
                    profile_ticks = 0
                    profile_times = [0., 0., 0.]
            if args.check and finished():
                print("FINISH", arena.data.time, [(w.prefix, type(s).__name__, g.info["phase"], w.x, w.y)
                                                  for w,g,s,_ in arena.players], flush=True)
                break
            if arena.camera_worker:
                await asyncio.sleep(.001 if args.check else .015)
                continue
            if software_gl and not finished() and arena.data.time < next_draw:
                await asyncio.sleep(.001)
                continue
            next_draw = arena.data.time + .08
            glfw.make_context_current(window)
            rect = mujoco.MjrRect(0, 0, *glfw.get_framebuffer_size(window))
            mujoco.mjv_updateScene(arena.model, arena.data, opt, None, cam, mujoco.mjtCatBit.mjCAT_ALL, scene)
            mujoco.mjr_render(rect, scene, ctx)
            phase = arena.referee.goal or ("Time up" if finished() else "Manual" if controlled else home.info["phase"])
            controls = ""
            if controlled:
                controls = "\n".join(f"{e.name}: {e.ip}:{e.port} UDP" + ("  [FPV]" if e.owner else "")
                                      for e in ports)
                controls += f"\nKeyboard: {ports[selected].name}    Tab: switch player\nWASD: walk   Q/E: turn   Space: kick   G: get up\n"
            mujoco.mjr_overlay(mujoco.mjtFont.mjFONT_NORMAL, mujoco.mjtGridPos.mjGRID_TOPLEFT, rect,
                               f"{args.home} vs {args.away}    {int(arena.data.time)} / 300 s    {phase}\n"
                               +controls+"R: restart   Esc: match setup\n"+status, "", ctx)
            glfw.swap_buffers(window)
            await asyncio.sleep(.001 if args.check else .015)
    finally:
        for endpoint in ports:
            await endpoint.close()
        if pending is not None:
            tasks.append(pending)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        glfw.make_context_current(window)
        if ctx is not None:
            ctx.free()
        for worker in arena.camera_workers.values():
            worker.close()
        if camera_files:
            camera_files.cleanup()
        if arena.renderer:
            arena.renderer.close()
    return restart


async def run(args):
    initialized = glfw.init()
    try:
        window = glfw.create_window(1000, 720, f"Roki Football | {args.home} vs {args.away}", None, None)
        if not window and sys.platform == "win32" and os.environ.get("ROKI_SOFTWARE_GL") != "1":
            print("OpenGL fallback:", initialized, glfw.get_error(), flush=True)
            glfw.terminate()
            result = subprocess.run([sys.executable, "-I", "-B", *sys.argv],
                                    stdout=sys.stdout, stderr=sys.stderr,
                                    env={**os.environ, "ROKI_SOFTWARE_GL": "1", "GALLIUM_DRIVER": "llvmpipe"})
            raise SystemExit(result.returncode)
        if not initialized or not window:
            raise RuntimeError("OpenGL window unavailable")
        glfw.make_context_current(window)
        glfw.swap_interval(0 if args.check else 1)
        while await play(window, args):
            pass
    finally:
        glfw.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=int, choices=(1,2,3), required=True)
    parser.add_argument("--away", type=int, choices=(0,1,2,3), required=True)
    parser.add_argument("--field", choices=("plain","large","stripes","spectators"), required=True)
    parser.add_argument("--programs", nargs="+", choices=("simple","roki2soccer","manual"), required=True)
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--ip", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18094)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if len(args.programs) != args.home + args.away or not 1 <= args.port <= 65530:
        parser.error("Choose one controller per robot. Base port must be 1..65530.")
    # On Windows the proactor queues each RTP datagram behind the previous
    # completion. A keyframe can delay heartbeat replies on the shared socket.
    # Selector UDP writes go straight to the nonblocking socket.
    if sys.platform == "win32":
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(run(args))
    else:
        asyncio.run(run(args))
