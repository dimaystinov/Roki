"""Single Simple Football penalty from a one-metre run-up."""
import asyncio
import math
import time
from roki_ng.body.calibration import wrap
from roki_ng.supervisor.game.simple_football import SimpleFootball
from roki_ng.detection.football import assemble_goals, free_goal_windows
from roki_ng.supervisor.game.ball_kick_test import kick_alignment


class PenaltyFootball(SimpleFootball):
    def associate_posts(self, parts):
        # A penalty uses the physical opening regardless of team assignment.
        return parts


def corner_target(goal, ball, margin):
    """Prefer the widest free part in the outer quarters of the goal."""
    a, b = goal['ends']
    width = math.dist(a, b)
    if not width:
        return None
    candidates = []
    for left, right in free_goal_windows(goal, margin):
        lo, hi = sorted(math.dist(a, p) / width for p in (left, right))
        for start, end in ((lo, min(hi, .25)), (max(lo, .75), hi)):
            if end <= start:
                continue
            t = (start + end) / 2
            x, y = (v + t * (w - v) for v, w in zip(a, b))
            bearing = math.atan2(y-ball[1], x-ball[0])
            candidates.append((round(end-start, 4), -abs(bearing), bearing))
    return max(candidates)[2] if candidates else None


async def penalty_aim(player, ball, revision, start_yaw):
    game = player.g
    # Stay on the goal between attempts. The side views also cover a clipped post.
    for attempt, pan in enumerate((0, 550, -550), start=1):
        if not game._same_plan(revision):
            return None, 'cancelled'
        player.describe('penalty_aim', f'Goal view {attempt}/3')
        scene = await player.look(pan, -220, goal_view=True, single_frame=True)
        deadline = time.monotonic() + .5
        while game._same_plan(revision):
            if (scene and scene.get('valid') and scene.get('pose_id') == player.pose_id
                    and 0 <= time.monotonic() - scene.get('received', 0) <= .5):
                parts = scene.get('parts', [])
                colours = sorted({p['colour'] for p in parts if p['kind'] == 'opening'})
                for goal in assemble_goals(parts, [dict(colour=c) for c in colours]):
                    if goal.get('shootable'):
                        angle = corner_target(goal, ball, player.p['game.ball_diameter_m']/2 + .04)
                        if angle is not None:
                            yaw, _ = await game._imu()
                            return wrap(yaw + angle), 'penalty_corner'
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(.08)
            scene = await game._call('detection', 'football.status')
    if not game._same_plan(revision):
        return None, 'cancelled'
    return wrap(start_yaw + math.radians(30)), 'fallback_left_30'


async def run_penalty(player):
    game = player.g
    revision = game.revision
    start_yaw, _ = await game._imu()
    if not game._same_plan(revision):
        return False
    player.describe('penalty_walk', 'Walk one metre straight')
    if not await player.move('game.walk', dict(kind='opening_follow_steps', distance_m=1.0)):
        return False
    target = None
    player.near = True
    for _ in range(24):
        if not game._same_plan(revision):
            return False
        player.describe('penalty_ball', 'Locate ball at striking foot')
        view = await player.look(0, player.ball_tilt(), wait_ball=True)
        if not game._same_plan(revision):
            return False
        ball = (view or {}).get('ball')
        if not ball:
            continue
        if target is None:
            target, source = await penalty_aim(player, ball, revision, start_yaw)
            if target is None or not game._same_plan(revision):
                player.describe('penalty_unresolved', source)
                return False
            game.info['shot_aim'] = dict(source=source, heading_rad=target)
            game.s.log('game', 'INFO', f'Penalty aim: {source}, heading={math.degrees(target):.1f} deg')
            continue
        yaw, _ = await game._imu()
        if not game._same_plan(revision):
            return False
        delta = wrap(target - yaw)
        if abs(delta) > math.radians(4):
            if not await player.turn(delta, alignment=True, tolerance=4):
                return False
            continue
        player.last_scene = view
        x, y = ball
        foot = view.get('foot')
        visual = player.visual_strike_ready(foot)
        leg = foot['leg'] if visual else ('left' if y > 0 else 'right')
        offset = player.p['game.kick_offset_mm'] * (1 if leg == 'left' else -1)
        ready, direction, fraction, _, _ = kick_alignment(player.p, x*1000, y*1000, offset)
        if visual or ready:
            player.describe('penalty_kick', 'Shoot into selected corner')
            return await player.move('motion.kick', dict(leg=leg, power=100, offset=0))
        if not await player.jump(direction, fraction, alignment=True):
            return False
        # Keep the selected IMU bearing during short toe-alignment hops.
    player.describe('penalty_unresolved', 'Ball and free corner could not be aligned')
    return False
