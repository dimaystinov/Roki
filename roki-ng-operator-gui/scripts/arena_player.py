"""One physical pitch, with one independent controller per active robot."""
import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from play_soccer import manual, WALKS, TURNS, glfw, mujoco, Fault
from watch_match import Match
from arena_control import PlayerPort

HOME = ("", "ally_keeper_", "ally_wing_")
AWAY = ("visitor_", "keeper_", "visitor_wing_")


async def play(window, args):
    roster = HOME[:args.home] + AWAY[:args.away]
    programs = dict(zip(roster, args.programs))
    arena = Match(roster=roster, programs=programs, spectators=args.field == "spectators",
                  field_style=args.field if args.field in ("large","stripes") else "solid")
    glfw.make_context_current(window)
    ctx = mujoco.MjrContext(arena.model, mujoco.mjtFontScale.mjFONTSCALE_150)
    scene = mujoco.MjvScene(arena.model, maxgeom=6000)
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
                await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda endpoint=endpoint:endpoint, local_addr=(args.ip,args.port+i))
                ports.append(endpoint)
    except OSError:
        for endpoint in ports:
            await endpoint.close()
        ctx.free()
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
    try:
        while not restart and not glfw.window_should_close(window):
            glfw.poll_events()
            if pending is not None and pending.done():
                try:
                    pending.result()
                except asyncio.CancelledError:
                    pass
                except Fault as exc:
                    status = str(exc)
                pending = None
            if not finished():
                for endpoint in ports:
                    endpoint.tick()
                arena.advance()
                for wake, future in arena.waiters:
                    if wake <= arena.data.time + 1e-8 and not future.done():
                        future.set_result(None)
                arena.waiters = [(t, f) for t, f in arena.waiters if not f.done()]
                for task in tasks:
                    if task.done():
                        task.result()
            elif args.check:
                print("FINISH", arena.data.time, [(w.prefix, type(s).__name__, g.info["phase"], w.x, w.y)
                                                  for w,g,s,_ in arena.players], flush=True)
                break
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
        ctx.free()
        arena.renderer.close()
    return restart


async def run(args):
    initialized = glfw.init()
    try:
        window = glfw.create_window(1000, 720, f"Roki Football | {args.home} vs {args.away}", None, None)
        if not window and sys.platform == "win32" and os.environ.get("ROKI_SOFTWARE_GL") != "1":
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
    asyncio.run(run(args))
