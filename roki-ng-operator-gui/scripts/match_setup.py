"""Native match selection for the bundled game."""
import socket
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

PROGRAMS = {"Simple Football": "simple", "Roki2Soccer": "roki2soccer", "Управляемый": "manual"}
FIELDS = {"Соревновательное 3,40 × 2,40 м": "plain", "Большое 4,25 × 3,00 м": "large", "Полосатый газон": "stripes", "Со зрителями": "spectators"}


def setup(mode="auto"):
    root = tk.Tk()
    root.title("Roki Football — новый матч")
    main = ttk.Frame(root, padding=22)
    main.pack()
    field = tk.StringVar(value=next(iter(FIELDS)))
    ttk.Label(main, text="Поле").grid(row=0, column=0, sticky="w")
    ttk.Combobox(main, state="readonly", textvariable=field, values=list(FIELDS),width=30).grid(row=0,column=1,sticky="ew")
    addresses = ["127.0.0.1"]
    try:
        for record in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = record[4][0]
            if address not in addresses and not address.startswith("127."):
                addresses.append(address)
    except OSError:
        pass
    if sys.platform == "darwin":
        for nic in ("en0", "en1", "en2", "en3", "en4", "en5", "en6", "en7"):
            result = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", nic], capture_output=True, text=True)
            address = result.stdout.strip()
            if result.returncode == 0 and address and address not in addresses:
                addresses.append(address)
    host = tk.StringVar(value=addresses[-1] if mode == "server" else addresses[0])
    base = tk.StringVar(value="18094")
    teams = []
    for side, title in enumerate(("Наша команда", "Соперник")):
        group = ttk.LabelFrame(main, text=title, padding=10)
        group.grid(row=1,column=side,padx=4,pady=14,sticky="nsew")
        count = tk.IntVar(value=3)
        ttk.Label(group, text="Игроков").grid(row=0,column=0,sticky="w")
        ttk.Combobox(group, state="readonly", width=4, textvariable=count,
                     values=list(range(1 if side == 0 else 0,4))).grid(row=0,column=1,sticky="w")
        slots = []
        for i, role in enumerate(("Нападающий", "Вратарь", "Второй нападающий")):
            ttk.Label(group,text=role).grid(row=i+1,column=0,sticky="w",pady=4)
            items = list(PROGRAMS)
            value = tk.StringVar(value="Управляемый" if side == i == 0 and mode in ("manual", "server") else items[0])
            pick = ttk.Combobox(group,textvariable=value,values=items,state="readonly",width=15)
            pick.grid(row=i+1,column=1,padx=6)
            slots.append((value,pick))
        def refresh(*_, count=count, slots=slots):
            for i, (_, pick) in enumerate(slots):
                pick.configure(state="readonly" if i<count.get() else "disabled")
        count.trace_add("write", refresh)
        teams.append((count, slots))
    network = ttk.LabelFrame(main,text="Подключение Roki FPV · UDP",padding=8)
    network.grid(row=2,columnspan=2,sticky="ew",pady=6)
    ttk.Label(network,text="IP сервера").grid(row=0,column=0)
    ttk.Combobox(network,textvariable=host,values=addresses,state="normal",width=16).grid(row=0,column=1)
    ttk.Label(network,text="Начальный порт").grid(row=0,column=2,padx=(12,3))
    ttk.Entry(network,textvariable=base,width=7).grid(row=0,column=3)
    endpoints = tk.StringVar()
    ttk.Label(network,textvariable=endpoints,justify="left").grid(row=1,columnspan=4,sticky="w",pady=4)
    def update(*_):
        try:
            port = int(base.get())
            if not 1 <= port <= 65530: raise ValueError
        except ValueError:
            endpoints.set("Введите порт от 1 до 65530.")
            return
        lines = []
        for side,(count,slots) in enumerate(teams):
            for i,(value,_) in enumerate(slots[:count.get()]):
                if PROGRAMS[value.get()] == "manual":
                    label = ("Наши","Соперник")[side] + " · " + ("Нападающий","Вратарь","Второй нападающий")[i]
                    lines.append(f"{label}     {host.get()}:{port+side*3+i}")
        endpoints.set("\n".join(lines) or "Выберите «Управляемый» у нужных игроков.")
    for var in [base,host]+[count for count,_ in teams]+[v for _,slots in teams for v,_ in slots]:
        var.trace_add("write",update)
    update()
    def start():
        home,away = [count.get() for count,_ in teams]
        players = [PROGRAMS[value.get()] for count,slots in teams for value,_ in slots[:count.get()]]
        try:
            if not 1 <= int(base.get()) <= 65530: raise ValueError
        except ValueError:
            messagebox.showerror("Порт","Введите порт от 1 до 65530.")
            return
        try:
            import ipaddress
            ipaddress.IPv4Address(host.get())
        except ValueError:
            messagebox.showerror("Сервер", "Введите IPv4-адрес этого компьютера.")
            return
        if root.state() == "withdrawn":
            return
        root.withdraw()
        try:
            proc = subprocess.Popen([sys.executable,"-I","-B",str(Path(__file__).with_name("arena_player.py")),
                                     "--home",str(home),"--away",str(away),"--field",FIELDS[field.get()],
                                     "--ip",host.get(),"--port",base.get(),"--programs",*players],
                                    stdout=sys.stdout, stderr=sys.stderr)
        except OSError as exc:
            root.deiconify()
            messagebox.showerror("Матч",str(exc))
            return
        def poll():
            rc = proc.poll()
            if rc is None:
                root.after(250,poll)
                return
            root.deiconify()
            root.lift()
            if rc:
                messagebox.showerror("Матч","Игра завершилась с ошибкой. Проверьте IP сервера и свободны ли указанные UDP-порты.")
        poll()
    ttk.Label(main,text="Для одиночной тренировки выберите 1 игрока и 0 соперников.").grid(row=3,columnspan=2)
    ttk.Button(main,text="Начать матч",command=start).grid(row=4,columnspan=2,pady=(14,0))
    root.bind("<Return>",lambda _: start())
    root.mainloop()
