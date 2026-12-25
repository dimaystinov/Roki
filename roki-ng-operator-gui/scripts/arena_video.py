"""On-demand H.264/RTP head camera for one match participant."""
import secrets
import time
from fractions import Fraction

import av
from roki_ng.wire import Fault, number

OPS = ["videostream." + name for name in
       ("capabilities", "list", "status", "subscribe", "unsubscribe", "update", "stop")]


class HeadStream:
    def __init__(self, world):
        self.world = world
        self.output = self.track = self.ssrc = None
        self.next_frame = self.next_sim_frame = 0.
        self.frames = 0
        self.error = ""

    def close(self):
        output, self.output = self.output, None
        if output:
            output.close()
        self.ssrc = None

    def status(self):
        live = self.output is not None
        return dict(name="camera", title="Камера игрока", state="running" if live else "stopped",
                    available=True, subscribed=live, receivers=int(live), ssrc=self.ssrc,
                    error=self.error, producer=dict(requested=live, publishing=live and self.frames > 0),
                    settings=dict(width=800, height=650, fps=10, bitrate=1000000),
                    controls={k:dict(type="int", fixed=True) for k in ("width","height","fps","bitrate")})

    def command(self, op, body, ip, owner):
        if op == "videostream.list":
            return dict(items=[] if body.get("offset") else [self.status()], next_offset=None, total=1)
        if op == "videostream.capabilities":
            return dict(mtu=1200, max_receivers=1, exact_osd=False, rtcp=True)
        if body.get("name") != "camera":
            raise Fault("not_found", "Unknown camera")
        if op in ("videostream.subscribe","videostream.stop","videostream.update") and not owner:
            raise Fault("no_control", "Acquire control first")
        if op == "videostream.subscribe":
            port = number(body, "rtp_port", 0, 1, 65534, True)
            self.close()
            self.ssrc = secrets.randbelow(2**30)+1
            try:
                self.output = av.open(f"rtp://{ip}:{port}?pkt_size=1200", "w", format="rtp",
                                      options={"ssrc":str(self.ssrc), "payload_type":"96"})
                self.track = self.output.add_stream("libx264", rate=10)
                self.track.width, self.track.height = 800,650
                self.track.pix_fmt = "yuv420p"
                self.track.bit_rate = 1000000
                self.track.codec_context.thread_count = 1
                self.track.options = {"preset":"ultrafast", "tune":"zerolatency",
                                      "x264-params":"repeat-headers=1:keyint=10:scenecut=0"}
                self.output.start_encoding()
                self.next_frame, self.next_sim_frame, self.frames, self.error = 0., 0., 0, ""
            except Exception as exc:
                self.close()
                raise Fault("not_ready", str(exc)) from exc
        elif op in ("videostream.unsubscribe","videostream.stop"):
            self.close()
        elif op == "videostream.update" and body.get("settings"):
            raise Fault("invalid_argument", "Camera format is fixed")
        return self.status()

    def tick(self):
        now = time.monotonic()
        if not self.output or now < self.next_frame or self.world.data.time < self.next_sim_frame:
            return
        self.next_frame = now + .1
        self.next_sim_frame = self.world.data.time + .1
        try:
            frame = av.VideoFrame.from_ndarray(self.world.render(), format="bgr24")
            frame.pts, frame.time_base = self.frames, Fraction(1,10)
            for packet in self.track.encode(frame):
                self.output.mux(packet)
            self.frames += 1
        except Exception as exc:
            self.error = str(exc)
            self.close()
