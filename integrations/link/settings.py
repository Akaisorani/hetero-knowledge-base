"""One ephemeral, loopback-only configuration page per host."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

from hub import Hub, Problem, require
from settings_ui import PAGE


def configure_request(hub, data):
    action = data["action"]
    if action == "load":
        return dict(agent=hub.agent, preferences=hub.prefs,
                    libraries=hub.dispatch({"action":"libraries"}, True)["libraries"])
    if action == "save":
        return hub.preferences(data["ids"], data["notes"], data["recall"], data["mode"], data["limit"])
    require(action in ("discover","enroll") and data.get("server_id","").strip())
    return hub.dispatch({k:v for k,v in data.items()
                         if k in ("action","server_id","gateway","code","ids","username","proof")}, True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def send(self, code, value):
        page = isinstance(value,str)
        body = (value if page else json.dumps(value)).encode()
        self.send_response(code)
        self.send_header("Content-Type",("text/html" if page else "application/json")+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'none'; frame-ancestors 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host") != self.server.host:
            return self.send(404,{})
        self.send(200,PAGE)

    def do_POST(self):
        srv = self.server
        if (self.path != "/config" or self.headers.get("Host") != srv.host or
                self.headers.get("Origin") != "http://"+srv.host or
                not secrets.compare_digest(self.headers.get("X-Settings","").encode(),srv.token.encode())):
            return self.send(403,{"error":"请从插件重新打开设置"})
        try:
            length = int(self.headers["Content-Length"])
            require(0 < length <= 65536)
            data = json.loads(self.rfile.read(length))
            if data.get("action")=="close":
                srv.closed=True
                return self.send(200,dict(ok=True))
            result = configure_request(Hub(*srv.params),data)
            srv.last = time.monotonic()
        except Exception as exc:
            return self.send(400,dict(error=str(exc) if isinstance(exc,Problem) else "操作失败，请核对输入和连接状态"))
        self.send(200,result)


def create_server(args):
    server = HTTPServer(("127.0.0.1",0),Handler)
    server.params = (args.home,args.runtime,args.agent)
    server.host = "127.0.0.1:"+str(server.server_port)
    server.token = secrets.token_urlsafe(32)
    server.closed = False
    server.timeout = 2
    server.last = time.monotonic()
    return server


def terminal(args):
    require(sys.stdin.isatty(),"请在自己的终端交互配置")
    if input("连接新服务器？[y/N] ").lower()=="y":
        from portable import connect
        connect(args)
    hub = Hub(args.home,args.runtime,args.agent)
    items = configure_request(hub,dict(action="load"))["libraries"]
    for i,row in enumerate(items,1):
        print(i, "[✓]" if row["enabled"] else "[ ]",row["name"],row.get("path",row.get("server_id","")))
    selected = input("检索范围序号，用逗号分隔，回车保持现状，0 全不选 > ").strip().replace("，",",")
    ids = [v["id"] for v in items if v["enabled"]]
    if selected:
        nums = [] if selected=="0" else [int(i) for i in selected.split(",")]
        require(all(1<=n<=len(items) for n in nums))
        ids = [items[n-1]["id"] for n in nums]
    def option(label,default):
        answer = input(label+(" [Y/n] " if default else " [y/N] ")).strip()
        return answer.lower()=="y" if answer else default
    recall = option("检索记忆",hub.recall)
    notes = option("允许写入个人记忆",hub.allow_notes)
    mode = "hybrid" if option("混合检索（关闭后只按关键词）",hub.prefs.get("mode","hybrid")=="hybrid") else "lexical"
    limit = int(input("默认返回条数 1–20，回车保持现状 > ") or hub.prefs.get("limit",10))
    hub.preferences(ids,notes,recall,mode,limit)
    print("已保存",args.agent,"设置")


def configure(args):
    args.agent = args.agent or "codex"
    if args.terminal:
        return terminal(args)
    with create_server(args) as srv:
        url = "http://"+srv.host+"/#"+srv.token
        if args.no_browser or not webbrowser.open(url):
            print(url,flush=True)
        while not srv.closed and time.monotonic()-srv.last < 900:
            srv.handle_request()


def launch(hub):
    agent = hub.agent
    require(agent in ("codex","claude","dsh"))
    if sys.platform.startswith("linux") and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        import shlex
        exe = Path(sys.argv[0]).resolve()
        command = shlex.quote(str(exe)) if exe.name=="kb-link" else "kb-link"
        return dict(opened=False,command=command+" configure --terminal --agent "+agent)
    cmd = [sys.executable]
    if not getattr(sys,"frozen",False):
        cmd.append(str(Path(sys.argv[0]).resolve()))
    subprocess.Popen(cmd+["configure","--agent",agent,"--home",str(hub.root),"--runtime",str(hub.runtime)],
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),start_new_session=os.name!="nt")
    return dict(opened=True)
