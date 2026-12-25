"""Loopback-only protocol fixture. Never connects to physical hardware."""

import socket
import threading
from copy import deepcopy

import msgpack

from operator_gui.packet import envelope


def video_output(name):
    settings = dict(width=800, height=650, fps=60., bitrate=2000000)
    controls = dict(width=dict(type="int", fixed=True), height=dict(type="int", fixed=True),
                    fps=dict(type="float", min=1, max=120), bitrate=dict(type="int", min=100000, max=20000000))
    if name == "stream":
        settings.update(sensor_width=1600, sensor_height=1300, sensor_depth=10)
        controls.update(width=dict(type="int", min=16, max=1600), height=dict(type="int", min=16, max=1300),
                        sensor_width=dict(type="int", min=16, max=1600), sensor_height=dict(type="int", min=16, max=1300),
                        sensor_depth=dict(type="int", choices=[8, 10]))
    else:
        settings["max_fps"] = 15.
        controls["max_fps"] = dict(type="float", min=1, max=120, live=True)
    return dict(name=name, title=name, state="stopped", available=True, reason="", settings=settings,
                controls=controls, subscribed=False, receivers=0, producer=dict(requested=False, publishing=False),
                ssrc=None)


class FakeRobot:
    def __init__(self, port=0, robot_id="LOCAL-TEST"):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.robot_id = robot_id
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.requests = []
        self.errors = []
        self.client = None
        self.cache = {}
        self.drop_once = set()
        self.silent = False
        self.sequence = 0
        self.log_id = 0
        self.game_role = 'FIRA_penalty_Goalkeeper'
        self.game_entry = 'goalkeeper'
        self.game_paused = self.game_pickup = self.game_ready = self.game_confirm = False
        self.game_running = True
        self.mode = "GAME"
        self.owner = None
        self.jobs = {}
        self.values = {}
        self.head = {"pan": 0, "tilt": 0}
        self.subscriptions = {}
        self.power_sample = dict(valid=True, age_ms=5, data=dict(
            voltage_v=12.04, adc_raw=3253, valid=True, simulated=True, error=None))
        self.streams = {n: video_output(n) for n in ("stream", "camera", "localisation")}
        self.video_run = 0
        self.camera_running = False
        self.camera_exposure = 8000
        self.localisation_enabled = False
        self.localisation_running = False
        self.localisation_age = 10
        self.thread.start()

    def close(self):
        self.stop_event.set()
        self.thread.join(2)
        self.sock.close()

    def _send(self, packet, address=None):
        raw = msgpack.packb(packet, use_bin_type=True)
        assert len(raw) <= 1400, len(raw)
        self.sock.sendto(raw, address or self.client)

    def send_log(self, message="camera ready", level="INFO", skip=0):
        self.sequence += 1 + skip
        self.log_id += 1
        packet = envelope("sample", "log.sample", {"records": [dict(record_sequence=self.log_id,
                          monotonic_ns=self.log_id * 1000000, source="camera", level=level,
                          message=message)], "dropped": 0}, 0)
        self._send(packet)

    def game_state(self):
        return dict(running=self.game_running, state="searching" if self.game_running else "stopped",
                    role=self.game_role, entry=self.game_entry, phase='searching',
                    paused=self.game_paused, pickup=self.game_pickup, pickup_ready=self.game_ready,
                    pickup_confirmation_required=self.game_confirm, reason="", decision="hold", ball=None,
                    travel_m=0., job_id=None)

    def sample(self, topic):
        if topic == "body.power":
            return dict(topic=topic, **self.power_sample)
        if topic == "localisation.state":
            state=self._result('localisation.status', {})
            return dict(topic=topic, valid=state['running'] and state['result']['valid'], age_ms=5, data=state)
        data = ({"camera": {"alive": True, "state": "idle"}} if topic == "system.workers"
                else self.game_state() if topic == "game.state"
                else {"head": dict(self.head)} if topic == "motion.state"
                else {"state": "idle", "enabled": False})
        return dict(topic=topic, valid=True, source_mono_ns=123456, age_ms=5, data=data)

    def send_data(self, topic, sequence):
        self.sequence += 1
        body = dict(self.sample(topic), subscription=topic, sequence=sequence)
        packet = envelope("sample", "data.sample", body, 0)
        self._send(packet)

    def _run(self):
        while not self.stop_event.is_set():
            try:
                raw, address = self.sock.recvfrom(1401)
            except (socket.timeout, ConnectionResetError):
                # Windows сообщает ICMP от уже закрытого UDP-клиента через recvfrom.
                # Сервер остаётся доступен следующему подключению теста.
                continue
            try:
                message = msgpack.unpackb(raw, raw=False)
                message.setdefault('body', {})
                assert "v" not in message
                self.requests.append(dict(message, op=message.get("op", message["kind"])))
                if self.silent:
                    continue
                self.client = address
                op, ident = message.get("op", message["kind"]), message.get("id", 0)
                if message["kind"] == "sample":
                    assert op == "motion.drive" and self.owner == address[0]
                    self.on_drive(message["body"])
                    continue
                if op == "hello":
                    assert "versions" not in message["body"]
                    body = dict(robot_id=self.robot_id, operator_ip=address[0], heartbeat_ms=500,
                                session_timeout_ms=2000, drive_timeout_ms=350, state=self.mode,
                                max_datagram=1400)
                    self._send(envelope("welcome", "hello", body, ident), address)
                    continue
                assert "session" not in message and "token" not in message
                key = (address, ident)
                if key not in self.cache:
                    try:
                        payload = {"result": self._result(op, message["body"])}
                    except Exception as exc:
                        if not hasattr(exc, "as_dict"):
                            raise
                        payload = {"error": exc.as_dict()}
                    self.cache[key] = envelope("response", op, payload, ident)
                if op in self.drop_once:
                    self.drop_once.remove(op)
                    continue
                self._send(self.cache[key], address)
            except Exception as exc:
                self.errors.append(repr(exc))

    def video_availability(self):
        return dict(stream=not self.camera_running, camera=self.camera_running,
                    localisation=self.localisation_running)

    def on_drive(self, body):
        """Hook used by the local MuJoCo robot; fixtures ignore drive samples."""

    def _result(self, op, body):
        if op == "session.heartbeat":
            return {"state": self.mode}
        if op == "session.close":
            return {"closing": True}
        if op == "log.subscribe":
            return {"subscription_id": "logs", "after": self.log_id}
        if op == "system.status":
            return dict(state=self.mode, owner=self.owner, counters={},
                        workers={"motherboard": {"alive": True, "state": "ready"}})
        if op == "system.capabilities":
            return dict(simulated=True, future=["video", "osd"],
                        **({"localisation":{"mode":"stationary_correction"}} if self.localisation_enabled else {}))
        if op in ("game.start", "game.stop", "game.status", "game.pause", "game.resume", "game.pickup"):
            if op != "game.status":
                assert self.owner == self.client[0]
            if op == "game.start":
                assert self.mode == "MANUAL" or (self.mode == 'GAME' and self.game_pickup and self.game_ready)
                assert body['strategy'] in ('FIRA_penalty_Goalkeeper', 'forward', 'ball_kick_test', 'simple_football', 'simple_goalkeeper', 'danger_football')
                assert set(body) <= {'strategy', 'entry', 'delay_seconds', 'kick_direction'}
                if 'kick_direction' in body:
                    assert body['strategy'] == 'danger_football'
                    assert body['kick_direction'] in ('straight', 'left', 'right', 'kickoff_left')
                assert type(body['delay_seconds']) is int
                assert 0 <= body['delay_seconds'] <= 30
                self.game_role = body['strategy']
                if self.game_role in ('forward', 'simple_football', 'danger_football'):
                    self.game_entry = body.get('entry', 'center')
                    assert self.game_entry in ('center', 'left', 'right')
                else:
                    assert 'entry' not in body
                    self.game_entry = 'center' if self.game_role == 'ball_kick_test' else 'goalkeeper'
                self.game_paused = self.game_pickup = self.game_ready = self.game_confirm = False
                self.game_running = True
                self.mode = "GAME"
            elif op == "game.stop":
                self.game_running = False
                self.mode = "MANUAL"
            elif op in ('game.pause', 'game.resume'):
                assert self.mode == 'GAME' and self.game_running and not self.game_pickup
                self.game_paused = op == 'game.pause'
            elif op == 'game.pickup':
                assert self.mode == 'GAME' and self.game_running
                if body.get('confirm'):
                    assert self.game_pickup and self.game_confirm
                    self.game_confirm = False
                self.game_pickup = self.game_paused = True
                self.game_ready = not self.game_confirm
            return self.game_state()
        if op.startswith('localisation.'):
            assert self.localisation_enabled
            if op=='localisation.start':
                assert self.owner==self.client[0] and self.mode=='MANUAL'
                assert self.owner == self.client[0]
                assert len(body['prior'])==3
                self.localisation_running=True
            elif op=='localisation.stop':
                assert self.owner == self.client[0]
                self.localisation_running=False
            return dict(state='ready',running=self.localisation_running,mode='visual_pose',
                        age_ms=self.localisation_age,error=None,configuration_id='a'*16,
                        geometry=dict(length=3.35,width=2.35,carpet_length=4.,carpet_width=3.,
                                      paint_width=.05,circle_diameter=.5),
                        result=dict(candidate=[-1.2,-.8,.4],valid=getattr(self,'localisation_fit','weak')=='matched',fit_state=getattr(self,'localisation_fit','weak'),
                                    lines=5,circle=True,inlier_fraction=.4,median_residual_m=.15,
                                    frame_sequence=123) if self.localisation_running else None)
        if op == "camera.capabilities":
            return dict(sensor=dict(width=1600,height=1300,depth=10),
                        output=dict(width=800,height=650,format="BGR"),geometry_mutable=False,
                        imu_required=True,frame_duration_us=dict(min=8333,max=100000,default=16667))
        if op == "camera.controls.list":
            return dict(items=[dict(key="camera.exposure_us",type="int",min=1,max=16667,
                                    default=8000,value=self.camera_exposure,supported=None,
                                    description="Выдержка, мкс")],next_offset=None)
        if op in ("camera.controls.set","camera.controls.save"):
            self.camera_exposure=body["values"]["camera.exposure_us"]
            return dict(values=body["values"],saved=op.endswith("save"))
        if op in ("camera.start","camera.stop","camera.status"):
            if op!="camera.status":
                assert self.owner == self.client[0]
                self.camera_running=op=="camera.start"
            return dict(running=self.camera_running,sequence=12,frame_duration_us=16667,
                        requested_controls=dict(exposure_us=self.camera_exposure),
                        imu_sync=dict(state="synced" if self.camera_running else "idle"),error=None)
        if op == "system.operations":
            items = ["system.status"] + ["videostream." + suffix for suffix in
                    ("capabilities", "list", "status", "subscribe", "unsubscribe", "update", "stop")]
            start, limit = body.get("offset", 0), body.get("limit", 12)
            return dict(items=items[start:start+limit], next_offset=start+limit if start+limit<len(items) else None)
        if op.startswith("videostream."):
            available = self.video_availability()
            for name, item in self.streams.items():
                item["available"] = available.get(name, True)
                item["reason"] = "" if item["available"] else "producer_unavailable"
            if op == "videostream.list":
                assert body["limit"] == 1
                start = body["offset"]
                items = list(self.streams.values())
                return deepcopy(dict(items=items[start:start+1], total=len(items),
                                     next_offset=start+1 if start+1<len(items) else None))
            if op == "videostream.capabilities":
                return dict(mtu=1400, max_receivers=4, exact_osd=False, rtcp=False)
            item = self.streams[body["name"]]
            if op == "videostream.subscribe":
                assert "settings" not in body
                if item["state"] not in ("starting", "running"):
                    assert self.owner == self.client[0] and item["available"]
                    self.video_run += 1
                    item.update(state="running", ssrc=1234+self.video_run)
                if not item["subscribed"]:
                    item["receivers"] += 1
                if body.get("transport") == "session-rtp-v1":
                    assert item.get("session_rtp") == body["transport"]
                    item.update(subscribed=True, transport=body["transport"])
                else:
                    item.update(subscribed=True, destination=["127.0.0.1",body["rtp_port"]])
                item["producer"] = dict(requested=True, publishing=True)
            elif op == "videostream.unsubscribe":
                if item["subscribed"]:
                    item["receivers"] -= 1
                item["subscribed"] = False
                if not item["receivers"]:
                    item.update(state="stopped", producer=dict(requested=False, publishing=False))
            elif op == "videostream.stop":
                assert self.owner == self.client[0]
                item.update(state="stopped", subscribed=False, receivers=0, producer=dict(requested=False, publishing=False))
            elif op == "videostream.update":
                assert self.owner == self.client[0]
                for key, value in body["settings"].items():
                    meta = item["controls"][key]
                    assert not meta.get("fixed")
                    assert item["state"] in ("stopped", "failed") or meta.get("live")
                    item["settings"][key] = value
            else:
                assert op == "videostream.status", op
            return deepcopy({k:v for k,v in item.items() if k not in ("controls", "title", "destination")})
        if op == "data.list":
            return {"items": [dict(name=t, kind="state", max_rate_hz=10)
                              for t in ("system.workers", "motion.state", "camera.state", "detection.state")]
                    + [dict(name="body.power", kind="state", max_rate_hz=1)]}
        if op == "data.snapshot":
            return self.sample(body["topic"])
        if op == "data.subscribe":
            self.subscriptions[body["topic"]] = body["rate_hz"]
            return dict(subscription_id=body["topic"], rate_hz=body["rate_hz"])
        if op == "data.unsubscribe":
            self.subscriptions.pop(body["subscription_id"], None)
            return {}
        if op in ("motion.slots", "params.keys"):
            items = ([f"slot_{i:02}" for i in range(57)] if op == "motion.slots"
                     else ["head.field_tilt", "motion.max_step_mm", "logging.stdout_enabled"])
            start, limit = body.get("offset", 0), body.get("limit", 8)
            end = min(len(items), start + limit)
            return {"items": items[start:end], "total": len(items), "next_offset": end if end < len(items) else None}
        if op == "test.list":
            return {"items": ["run_test", "jump_test", "rotation_test", "kick_test"]}
        if op == "test.describe":
            result = dict(name=body["name"], title="Ходьба", parameters={
                "mode": {"choices": ["short", "long", "custom"], "default": "short"},
                "cycles": {"type": "int", "min": 1, "max": 100, "default": 10, "when": "custom"},
                "right_leg": {"type": "bool", "default": True, "when": "custom"}})
            if body['name'] == 'run_test':
                mode = body.get('mode', 'short')
                result['progress_max'] = (body.get('cycles', 10) if mode == 'custom' else
                                          11 if mode == 'short' else 21)
            return result
        if op == "params.describe":
            if body['key'] == 'motion.kick_type':
                return dict(key=body['key'], type='str', default='software',
                            choices=['software', 'controller'], apply='next_job',
                            description='Тип удара')
            return dict(key=body["key"], type="int", default=-1500, min=-2600, max=950,
                        apply="next_operation", description="Положение головы для поля")
        if op == "params.get":
            if body['key'] == 'game.use_visual_localisation':
                return {'key': body['key'], 'value': self.values.get(body['key'], True)}
            return {"key": body["key"], "value": self.values.get(body["key"],
                    'software' if body['key'] == 'motion.kick_type' else -1500)}
        if op == "control.acquire":
            self.owner = self.client[0]
            return {"owner": self.owner}
        if op == "job.status":
            return self.jobs[body["job_id"]]
        if op in ("mode.set", "params.set", "test.start", "control.release") or op.startswith("motion."):
            assert self.owner == self.client[0]
            if op == "mode.set":
                self.mode = body["mode"]
                if self.mode == "IDLE":
                    for job in self.jobs.values():
                        if job["status"] == "running":
                            job["status"] = "cancelled"
                return {"state": self.mode}
            if op == "control.release":
                self.owner = None
                self.mode = "IDLE"
                return {"released": True}
            if op == "params.set":
                self.values[body["key"]] = body["value"]
                return {"key": body["key"], "value": body["value"], "apply": "next_job"}
            if op.startswith("motion.stop"):
                for job in self.jobs.values():
                    job["status"] = "cancelled"
                return {"stopped": True}
            if op == "motion.head":
                self.head.update({axis: body[axis] for axis in ("pan", "tilt") if axis in body})
                return {"accepted": True, "target": dict(self.head)}
            assert self.mode == "MANUAL"
            job_id = str(len(self.jobs) + 1)
            self.jobs[job_id] = dict(job_id=job_id, operation=op, status="running", progress=0)
            if op == 'test.start':
                description = dict(body)
                if body['name'] == 'run_test':
                    mode = body.get('mode', 'short')
                    description['progress_max'] = (body.get('cycles', 10) if mode == 'custom' else
                                                    11 if mode == 'short' else 21)
                self.jobs[job_id]['test'] = description
                return dict(accepted=True, job_id=job_id, test=description, progress=0)
            return {"accepted": True, "job_id": job_id}
        raise AssertionError(f"Unexpected operation: {op}")
