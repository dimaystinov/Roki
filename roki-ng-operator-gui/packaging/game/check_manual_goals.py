"""Exercise manual 3v3 goals, crouch modes and UDP rebinding in MuJoCo."""
import asyncio
import math
from pathlib import Path
import sys

if len(sys.argv) > 2:
    sys.stdout = sys.stderr = open(sys.argv[2], "w", encoding="utf-8", buffering=1)
    import faulthandler
    faulthandler.enable()
    print("Checking packaged runtime", sys.version)

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
print('Loading simulator', flush=True)
from arena_player import (glfw, HOME, AWAY, Match, PlayerPort, match_socket, mujoco,
                          resume_after_goal, simplify_inter_robot_contacts)


async def main():
    print("Initializing GLFW", flush=True)
    assert glfw.init()
    glfw.window_hint(glfw.VISIBLE, glfw.FALSE)
    window = glfw.create_window(640, 480, "Match check", None, None)
    assert window
    glfw.make_context_current(window)
    print("Creating players", flush=True)
    roster = HOME + AWAY
    arena = Match(roster=roster, programs=dict.fromkeys(roster, "manual"),
                  spectators=False, field_style="solid")
    simplify_inter_robot_contacts(arena, roster)
    arena.renderer.close()
    arena.score = [0, 0]
    print("Starting match", flush=True)
    player = PlayerPort("test", arena.players[0][1])
    sock = match_socket("127.0.0.1", 0)
    port = sock.getsockname()[1]
    await asyncio.get_running_loop().create_datagram_endpoint(lambda: player, sock=sock)
    player.owner = "127.0.0.1"
    player.mode = "MANUAL"

    async def tick():
        arena.advance()
        if arena.referee.goal:
            resume_after_goal(arena)
        for deadline, future in arena.waiters:
            if deadline <= arena.data.time + 1e-8 and not future.done():
                future.set_result(None)
        arena.waiters = [(t, f) for t, f in arena.waiters if not f.done()]
        await asyncio.sleep(0)

    try:
        for _ in range(10):
            await tick()
        for colour, expected in (("blue", [1, 0]), ("yellow", [1, 1])):
            ref = arena.referee
            direction = math.copysign(1, ref.goals[colour])
            ref.ball.qpos[:3] = [direction * (ref.limits[0] + ref.radius - .0005), 0, ref.radius * 2]
            ref.ball.qvel[:] = [direction * 2, 0, 0, 0, 0, 0]
            mujoco.mj_forward(arena.model, arena.data)
            before = arena.data.time
            await tick()
            assert ref.goal is None and arena.score == expected, arena.score
            await tick()
            assert arena.data.time > before
        for op, args, pose in [
            ("motion.get_up", {"crouch": "centered"}, "crouch_centered"),
            ("motion.pose", {"name": "stand"}, "stand"),
            ("motion.pose", {"name": "crouch", "crouch": "on"}, "crouch"),
            ("motion.pose", {"name": "crouch", "crouch": "centered"}, "crouch_centered"),
            ("motion.pose", {"name": "base_stand"}, "base_stand"),
        ]:
            job = player.command(op, args, ("127.0.0.1", 12345))["job_id"]
            for _ in range(600):
                await tick()
                if not player.busy:
                    break
            assert player.jobs[job]["status"] == "completed", player.jobs[job]
            assert player.game.football_body.pose == pose
    finally:
        await player.close()
    with match_socket("127.0.0.1", port):
        print("PASS goals, motion, UDP rebind", flush=True)


if __name__ == "__main__":
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        try:
            runner.run(main())
        finally:
            glfw.terminate()
