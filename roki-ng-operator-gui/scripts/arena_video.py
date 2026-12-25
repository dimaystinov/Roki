"""On-demand H.264/RTP head camera for one match participant."""
import secrets
import socket
import time
from fractions import Fraction

import av
from roki_ng.wire import Fault, number

OPS = ["videostream." + name for name in
       ("capabilities", "list", "status", "subscribe", "unsubscribe", "update", "stop")]
SESSION_RTP = "session-rtp-v1"


class HeadStream:
    def __init__(self, world):
        self.world = world
        self.width, self.height = 800, 650
        self.output = self.track = self.ssrc = None
        self.destination = None
        self.relay = None
        self.sent_packets = 0
        self.next_frame = self.next_sim_frame = 0.
        self.frames = 0
        self.error = ""
        self.waiting = False
        self.generation = 0

    def close(self):
        self.generation += 1
        if self.relay is not None:
            self.relay.close()
            self.relay = None
        output, self.output = self.output, None
        if output and output is not True:
            output.close()
        self.ssrc = None
        self.destination = None

    def status(self):
        live = self.output is not None
        return dict(name="camera", title="Камера игрока", state="running" if live else "stopped",
                    session_rtp=SESSION_RTP, transport=SESSION_RTP if self.relay else "udp",
                    available=True, subscribed=live, receivers=int(live), ssrc=self.ssrc,
                    error=self.error, producer=dict(requested=live, publishing=live and self.frames > 0),
                    settings=dict(width=self.width, height=self.height, fps=20, bitrate=2500000),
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
            route = body.get("transport", "udp")
            if route not in ("udp", SESSION_RTP):
                raise Fault("invalid_argument", "Unknown RTP transport")
            if route == "udp":
                port = number(body, "rtp_port", 0, 1, 65534, True)
            self.close()
            self.ssrc = secrets.randbelow(2**30)+1
            try:
                if route == SESSION_RTP:
                    # Keep the encoder in its own process. Only the player socket
                    # talks to the network, always targeting the current peer.
                    self.relay = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    self.relay.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2_000_000)
                    self.relay.bind(("127.0.0.1", 0))
                    self.relay.setblocking(False)
                    ip, port = self.relay.getsockname()
                    self.sent_packets = 0
                worker = self.world.match.camera_workers.get(self.world.prefix)
                if worker:
                    self.destination = (ip, port, self.ssrc, bool(self.relay))
                    self.output = True
                else:
                    suffix = f"&rtcpport={port}" if self.relay else ""
                    self.output = av.open(f"rtp://{ip}:{port}?pkt_size=1200{suffix}", "w", format="rtp",
                                          options={"ssrc":str(self.ssrc), "payload_type":"96"})
                    self.track = self.output.add_stream("libx264", rate=20)
                    self.track.width, self.track.height = self.width, self.height
                    self.track.pix_fmt = "yuv420p"
                    self.track.bit_rate = 2500000
                    self.track.codec_context.thread_count = 1
                    self.track.options = {"preset":"ultrafast", "tune":"zerolatency",
                                          "x264-params":"repeat-headers=1:keyint=20:scenecut=0"}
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

    def forward_rtp(self, transport, peer):
        if self.relay is None or peer is None:
            return
        # Bound work per tick and discard RTCP and stale encoder output.
        for _ in range(256):
            try:
                packet = self.relay.recv(65535)
            except BlockingIOError:
                break
            if (12 < len(packet) <= 1200 and packet[0] == 0x80 and packet[1] & 127 == 96
                    and int.from_bytes(packet[8:12], "big") == self.ssrc):
                if transport.get_write_buffer_size() >= 64 * 1024:
                    continue  # Keep the control channel responsive on a slow NIC.
                transport.sendto(packet, peer)
                self.sent_packets += 1
                if self.sent_packets == 1:
                    print(f"RTP {SESSION_RTP} -> {peer[0]}:{peer[1]} SSRC={self.ssrc}", flush=True)

    def tick(self):
        now = time.monotonic()
        worker = self.world.match.camera_workers.get(self.world.prefix)
        if self.waiting:
            result = worker.take(self)
            if result is None:
                return
            self.waiting = False
            try:
                if isinstance(result, Exception):
                    raise result
                if self.output and self.pending_generation == self.generation:
                    if worker:
                        self.frames = result
                    else:
                        self._encode(result)
            except Exception as exc:
                self.error = str(exc)
                self.close()
            # If rendering took a full frame period, submit the next snapshot
            # immediately instead of waiting one extra physics tick.
        if not self.output or now < self.next_frame or (
            not worker and self.world.data.time < self.next_sim_frame
        ):
            return
        self.next_frame = now + .05
        self.next_sim_frame = self.world.data.time + .05
        if worker:
            if worker.request(self, self.world.prefix, self.destination):
                self.waiting = True
                self.pending_generation = self.generation
            else:
                self.error = "Camera process stopped"
                self.close()
            return
        try:
            self._encode(self.world.render())
        except Exception as exc:
            self.error = str(exc)
            self.close()

    def _encode(self, pixels):
        frame = av.VideoFrame.from_ndarray(pixels, format="bgr24")
        frame.pts, frame.time_base = self.frames, Fraction(1,20)
        for packet in self.track.encode(frame):
            self.output.mux(packet)
        self.frames += 1
