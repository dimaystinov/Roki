"""Read the displayed MuJoCo framebuffer and world state of the release player."""
import csv
import os
import sys
from pathlib import Path

def watch(frame, event, arg):
    if event != 'call' or frame.f_code.co_name != 'match' or not frame.f_code.co_filename.endswith('play_soccer.py'):
        return
    sys.setprofile(None)
    import cv2
    import glfw
    import mujoco
    import numpy as np
    out = Path(os.environ['MATCH_OUTPUT'])
    log = (out/'match.csv').open('w', newline='', buffering=1)
    rows = csv.writer(log)
    rows.writerow(('frame','time','phase','robot_x','robot_y','ball_x','ball_y','ball_z','goal','status'))
    swap = glfw.swap_buffers
    video = None
    count = 0
    def observe(window):
        nonlocal video, count
        state = sys._getframe(1).f_locals
        world = state['world']
        t = world.data.time
        if t >= count / 10:
            rect = state['rect']
            if video is None:
                video = cv2.VideoWriter(str(out/'match.avi'), cv2.CAP_OPENCV_MJPEG,
                    cv2.VideoWriter_fourcc(*'MJPG'), 10, (rect.width,rect.height))
                if not video.isOpened():
                    raise RuntimeError('Could not open match recorder')
            rgb = np.empty((rect.height,rect.width,3), dtype=np.uint8)
            mujoco.mjr_readPixels(rgb,None,rect,state['ctx'])
            bgr = np.ascontiguousarray(rgb[::-1,:,::-1])
            while t >= count / 10:
                video.write(bgr)
                count += 1
            rows.writerow((count,round(t,4),state['phase'],world.x,world.y,
                *world.data.qpos[world.ball_qpos:world.ball_qpos+3],world.referee.goal or '',state['status']))
        swap(window)
        if state['finished']:
            video.release()
            log.close()
            (out/'finished.txt').write_text(f'{t:.3f}s {state["phase"]}',encoding='utf-8')
            glfw.set_window_should_close(window, True)
    glfw.swap_buffers = observe
sys.setprofile(watch)
