import asyncio
import json
import sys
import time
from pathlib import Path

import cv2
import mujoco

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str((ROOT / 'engine-current').resolve() / 'roki-ng-operator-gui/scripts'))
from arena_player import HOME, AWAY, Match, PlayerPort


async def run(cfg):
    roster = HOME + AWAY
    programs = dict(zip(roster, cfg['players'], strict=True))
    arena = Match(roster=roster, programs=programs, spectators=cfg['field']=='spectators',
                  field_style=cfg['field'] if cfg['field'] in ('large','stripes') else 'solid')
    # MuJoCo expresses clipping distances in units of scene extent.
    arena.model.vis.map.znear = .02 / arena.model.stat.extent
    endpoints, jobs = [], []
    camera = mujoco.MjvCamera()
    camera.lookat[:] = (0,0,.15)
    camera.azimuth, camera.elevation, camera.distance = 100,-50,arena.settings['viewer']['distance_m']
    names = ('Home forward','Home keeper','Home wing','Away forward','Away keeper','Away wing')
    score = [0,0]
    next_update = 0
    try:
        for player in arena.players:
            world, game, _, _ = player
            i = roster.index(world.prefix)
            if programs[world.prefix] == 'manual':
                endpoint = PlayerPort(names[i],game)
                await asyncio.get_running_loop().create_datagram_endpoint(lambda e=endpoint:e,local_addr=(cfg['ip'],cfg['port']+i))
                endpoints.append(endpoint)
            else:
                jobs.append(asyncio.create_task(arena.player(*player)))
        while arena.data.time < cfg['seconds']:
            start = time.monotonic()
            for e in endpoints: e.tick()
            arena.advance()
            if arena.referee.goal:
                score[0 if arena.referee.goal=='goal_blue' else 1] += 1
                ref = arena.referee
                ref.ball.qpos[:] = [0,0,ref.radius,1,0,0,0]
                ref.ball.qvel[:] = 0
                offset = arena.model.joint('soccer_ball_joint').dofadr.item()
                arena.data.qacc_warmstart[offset:offset+6] = 0
                ref.reset()
                mujoco.mj_forward(arena.model,arena.data)
            for wake, future in arena.waiters:
                if wake <= arena.data.time+1e-8 and not future.done(): future.set_result(None)
            arena.waiters = [(t,f) for t,f in arena.waiters if not f.done()]
            for job in jobs:
                if job.done(): job.result()
            if start >= next_update:
                arena.renderer.update_scene(arena.data,camera=camera)
                img = cv2.cvtColor(arena.renderer.render(),cv2.COLOR_RGB2BGR)
                ok, data = cv2.imencode('.jpg',img,[cv2.IMWRITE_JPEG_QUALITY,78])
                if ok:
                    (ROOT/'field.tmp').write_bytes(data.tobytes())
                    (ROOT/'field.tmp').replace(ROOT/'field.jpg')
                state={'time':round(arena.data.time,1),'score':score,'connections':{str(e.port):e.owner for e in endpoints}}
                (ROOT/'stats.tmp').write_text(json.dumps(state))
                (ROOT/'stats.tmp').replace(ROOT/'stats.json')
                next_update = start+.5
            await asyncio.sleep(max(.001,.02-(time.monotonic()-start)))
        state.update(time=cfg['seconds'],score=score,connections={})
        (ROOT/'stats.tmp').write_text(json.dumps(state))
        (ROOT/'stats.tmp').replace(ROOT/'stats.json')
    finally:
        for job in jobs: job.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        for e in endpoints: await e.close()
        arena.renderer.close()


asyncio.run(run(json.loads((ROOT/'settings.json').read_text())))
