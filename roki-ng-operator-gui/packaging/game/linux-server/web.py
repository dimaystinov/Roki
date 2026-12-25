import ipaddress
import json
import os
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
settings = Path('settings.json')
addresses = [str(ipaddress.IPv4Address(ip.strip())) for ip in os.getenv("ROKI_MATCH_IPS", "127.0.0.1").split(",")]
options = "".join(f"<option>{ip}</option>" for ip in addresses).encode()
defaults = dict(players=['manual','simple','roki2soccer','manual','simple','simple'],field='plain',ip=addresses[0],port=18094,seconds=300)
if not settings.exists(): settings.write_text(json.dumps(defaults))
lock = threading.Lock()
proc = None
def active(): return proc is not None and proc.poll() is None

class Panel(BaseHTTPRequestHandler):
    def send(self, code, body, mime='application/json'):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)
    def log_message(self,*args): pass
    def do_GET(self):
        path = self.path.partition('?')[0]
        if path == '/': return self.send(200,Path('index.html').read_bytes().replace(b'<!--MATCH_IPS-->', options),'text/html; charset=utf-8')
        if path == '/field.jpg' and Path('field.jpg').exists(): return self.send(200,Path('field.jpg').read_bytes(),'image/jpeg')
        if path != '/status': return self.send(404,b'{}')
        with lock:
            stats=json.loads(Path('stats.json').read_text()) if Path('stats.json').exists() else {}
            state='Запуск' if active() and not stats else 'Идёт матч' if active() else 'Остановлен'
            if proc and proc.poll()==0: state='Завершён'
            if proc and proc.poll() not in (0,None,-signal.SIGTERM): state='Ошибка запуска'
            self.send(200,json.dumps(dict(active=active(),state=state,cfg=json.loads(settings.read_text()),stats=stats)).encode())
    def do_POST(self):
        global proc
        if self.headers.get_content_type() != 'application/json':
            return self.send(415,b'{}')
        with lock:
            if self.path=='/stop':
                if active():
                    proc.terminate()
                    try: proc.wait(timeout=4)
                    except subprocess.TimeoutExpired: proc.kill();proc.wait()
                return self.send(200,b'{}')
            if self.path!='/start': return self.send(404,b'{}')
            if active(): return self.send(409,b'{}')
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<=4096: raise ValueError()
                c=json.loads(self.rfile.read(n))
                if (set(c)!=set(defaults) or c['ip'] not in addresses or c['field'] not in ('plain','large','stripes','spectators')
                    or type(c['port'])!=int or not 1024<=c['port']<=65530 or type(c['seconds'])!=int or not 5<=c['seconds']<=3600
                    or not isinstance(c['players'],list) or len(c['players'])!=6 or any(p not in ('simple','manual','roki2soccer') for p in c['players'])):raise ValueError()
            except (KeyError,ValueError,TypeError):return self.send(400,b'{}')
            Path('settings.tmp').write_text(json.dumps(c))
            Path('settings.tmp').replace(settings)
            for path in ('stats.json','field.jpg'):Path(path).unlink(missing_ok=True)
            with open('match.log','w') as log:
                proc=subprocess.Popen([sys.executable,'-u','match.py'],stdout=log,stderr=subprocess.STDOUT)
            self.send(200,b'{}')

def listen(ip):
    # Interfaces can come up after the service at boot.
    import time
    while True:
        try:
            with ThreadingHTTPServer((ip,8088),Panel) as server: server.serve_forever()
        except OSError: time.sleep(3)

for addr in addresses: threading.Thread(target=listen,args=(addr,),daemon=True).start()
signal.pause()
