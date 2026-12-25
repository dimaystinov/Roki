"""One Roki operator session and command queue per simulated player."""
import asyncio
import math
import time
from arena_video import HeadStream, OPS
from roki_ng.wire import Fault, choice, envelope, normalize_body, number, pack, unpack


class PlayerPort(asyncio.DatagramProtocol):
    def __init__(self, name, game):
        self.name, self.game = name, game
        self.peer = self.owner = self.task = self.drive = None
        self.last_seen = 0.
        self.mode = "IDLE"
        self.seq = -1
        self.cache = {}
        self.jobs = {}
        self.serial = 0
        self.video = HeadStream(game.world)

    def connection_made(self, transport):
        self.transport = transport
        self.ip, self.port = transport.get_extra_info("sockname")[:2]

    def halt(self):
        self.drive = None
        if self.task and not self.task.done():
            self.task.cancel()

    def release(self):
        self.video.close()
        self.halt()
        self.owner = None
        self.mode = "IDLE"

    def tick(self):
        now = time.monotonic()
        if self.peer and now-self.last_seen > 2:
            self.release()
            self.peer = None
            self.cache.clear()
        self.video.tick()
        if self.drive and self.mode == "MANUAL" and now-self.drive[0] < .35 and not self.busy:
            _,x,y,yaw = self.drive
            if abs(yaw) > .05:
                self.begin("game.jump", {"direction":"turn_left" if yaw>0 else "turn_right","fraction":1.})
            elif math.hypot(x,y) > .05:
                self.begin("game.walk", {"kind":"omni","course":math.atan2(y,x),"distance_m":.1,
                                         "heading":self.game.measured_yaw})

    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    def begin(self, op, args):
        if self.busy:
            raise Fault("busy","Robot is moving",True)
        self.serial += 1
        job = dict(job_id=str(self.serial),operation=op,status="running",progress=0)
        self.jobs[job["job_id"]] = job
        if len(self.jobs)>32:
            del self.jobs[next(iter(self.jobs))]
        async def execute():
            try:
                if op == "motion.get_up":
                    await self.game._body_motion(op,args)
                else:
                    await self.game._move(op,args)
                job.update(status="completed",progress=1)
            except asyncio.CancelledError:
                job.update(status="cancelled")
            except Exception as exc:
                job.update(status="failed",reason=str(exc))
        self.task = asyncio.create_task(execute())
        return dict(accepted=True,job_id=job["job_id"])

    def datagram_received(self, data, addr):
        try:
            msg = normalize_body(unpack(data))
            kind, ident, b = msg.get("kind"), msg.get("id",0), msg["body"]
            if not isinstance(ident,int):
                return
            if kind == "hello":
                if self.peer and self.peer != addr and time.monotonic()-self.last_seen <= 2:
                    return
                if self.peer != addr:
                    self.release()
                    self.cache.clear()
                    self.seq = -1
                self.peer = addr
                self.last_seen = time.monotonic()
                response = envelope("welcome",body=dict(robot_id=self.name,operator_ip=addr[0],
                    heartbeat_ms=500,session_timeout_ms=2000,drive_timeout_ms=350,state=self.mode,max_datagram=1400),id=ident)
            elif addr != self.peer:
                return
            else:
                self.last_seen = time.monotonic()
                op = msg.get("op")
                if kind == "sample":
                    seq = msg.get("sequence")
                    if op == "motion.drive" and self.owner and self.mode=="MANUAL" and type(seq) is int and seq>self.seq:
                        self.seq = seq
                        self.drive = (self.last_seen,*(number(b,k,0,-1.,1.) for k in ("x","y","yaw")))
                    return
                if kind != "request":
                    return
                if ident not in self.cache:
                    try:
                        body = {"result":self.command(op,b,addr)}
                    except Fault as exc:
                        body = {"error":exc.as_dict()}
                    self.cache[ident] = envelope("response",body=body,id=ident)
                    if len(self.cache)>128:
                        del self.cache[next(iter(self.cache))]
                response = self.cache[ident]
            self.transport.sendto(pack(response),addr)
        except (Fault,ValueError,TypeError):
            return

    def command(self, op, b, addr):
        if op == "system.operations":
            start = number(b, "offset", 0, 0, 1000, True)
            size = number(b, "limit", 12, 1, 100, True)
            items = ["system.status", *OPS]
            return dict(items=items[start:start+size], next_offset=start+size if start+size<len(items) else None)
        if op in OPS:
            return self.video.command(op,b,addr[0],self.owner)
        if op == "data.snapshot" and b.get("topic") == "motion.state":
            head = dict(zip(("pan","tilt"),self.game.world.head_targets))
            return dict(topic="motion.state",valid=True,age_ms=0,data=dict(head=head))
        if op in ("session.heartbeat","system.status"):
            return dict(state=self.mode,owner=self.owner,counters={},workers={})
        if op == "session.close":
            self.release()
            self.peer = None
            return {"closing":True}
        if op == "system.capabilities":
            return {"simulated":True}
        if op == "control.acquire":
            self.owner = addr[0]
            return {"owner":self.owner}
        if op == "log.subscribe":
            return {"subscription_id":"match","after":0}
        if op == "job.status":
            job = self.jobs.get(str(b.get("job_id")))
            if job:
                return job
            raise Fault("not_found","Unknown job")
        if not self.owner:
            raise Fault("no_control","Acquire control first")
        if op == "control.release":
            self.release()
            return {"released":True}
        if op == "mode.set":
            self.mode = choice(b,"mode",None,("MANUAL","IDLE"))
            if self.mode=="IDLE": self.halt()
            return {"state":self.mode}
        if op in ("motion.stop","motion.stop_graceful","motion.stop_hard"):
            self.halt()
            return {"stopped":True}
        if self.mode != "MANUAL":
            raise Fault("invalid_state","Select manual mode")
        if op == "motion.head":
            pan, tilt = self.game.world.head_targets
            self.game.world.command_head(number(b,"pan",pan,-2666,2666,True), number(b,"tilt",tilt,-2600,950,True))
            return dict(target=dict(zip(("pan","tilt"),self.game.world.head_targets)))
        if op == "motion.jump":
            direction = choice(b,"direction",None,("left","right","forward","backward","turn_left","turn_right"))
            return self.begin("game.jump",dict(direction=direction,fraction=number(b,"fraction",1.,.01,1.)))
        if op == "motion.kick":
            return self.begin(op,dict(leg=choice(b,"leg","right",("left","right")),power=number(b,"power",80,1,100,True),offset=0))
        if op == "motion.get_up":
            return self.begin(op,{})
        if op == "motion.pose":
            return self.begin(op,{"name":choice(b,"name","base_stand",("base_stand","crouch"))})
        raise Fault("not_supported",f"Unsupported match operation: {op}")

    async def close(self):
        self.release()
        if self.task:
            await asyncio.gather(self.task,return_exceptions=True)
        self.transport.close()
