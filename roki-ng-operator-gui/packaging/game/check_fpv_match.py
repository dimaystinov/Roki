"""Drive two players with the Roki FPV Qt controls and inspect their camera RTP."""
import os
import socket
import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from operator_gui.transport import Session
from operator_gui.control import Control

app = QCoreApplication([])
ip = sys.argv[1]
base = int(sys.argv[2])
sessions = [Session(), Session()]
controls = [Control(s, print) for s in sessions]
video = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
video.bind((ip,0))
video.setblocking(False)


def wait(condition, desc, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            print("PASS", desc, flush=True)
            return
        time.sleep(.01)
    raise RuntimeError(desc)


try:
    for s, offset in zip(sessions,(0,4)):
        s.connect_to(ip,base+offset)
    wait(lambda: all(s.connected for s in sessions),"two independent FPV connections")
    for c in controls:
        c.acquire()
    wait(lambda: all(c.owns for c in controls),"both controllers acquired")
    for c in controls:
        c.enterManual()
    wait(lambda: all(c.mode=="MANUAL" for c in controls),"both in manual mode")
    got = {}
    sessions[0].response.connect(lambda op,res,ctx: got.update({op:res}))
    sessions[0].request("videostream.subscribe",dict(name="camera",rtp_port=video.getsockname()[1]))
    wait(lambda: got.get("videostream.subscribe",{}).get("subscribed"),"camera subscribed")
    ssrc = got["videostream.subscribe"]["ssrc"]
    def has_video():
        try:
            frame = video.recv(2048)
        except BlockingIOError:
            return False
        return len(frame)>20 and frame[1]&127==96 and int.from_bytes(frame[8:12],"big")==ssrc
    wait(has_video,"H.264 RTP from selected player's camera")
    controls[0].hold("forward",True)
    stamp=time.monotonic()
    wait(lambda: time.monotonic()-stamp>.6,"forward drive held")
    controls[0].hold("forward",False)
    controls[1].kick("right",80)
    wait(lambda: controls[1].job.get("status")=="completed","second player's right-foot kick completed",90)
finally:
    video.close()
    for s in sessions:
        s.shutdown()
