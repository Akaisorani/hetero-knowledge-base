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

from hub import AGENTS, Hub, Problem, require
from settings_ui import PAGE


def configure_request(hub, data):
    action = data["action"]
    if action == "load":
        view=dict(agent=hub.agent, preferences=hub.prefs,
                  libraries=hub.dispatch({"action":"libraries"}, True)["libraries"])
        if hub.agent=="codeagent":
            from codeagent_capture import status
            view["captureStatus"]=status(hub)
        return view
    if action == "save":
        return hub.preferences(data["ids"], data["notes"], data["recall"], data["mode"],
                               capture=data.get("capture"))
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
    capture=None
    if args.agent=="codeagent" and notes:
        old=hub.grants.get("capture",{})
        choices=[item for item in items if item["id"] in ids and (item["id"]=="local" or item.get("personal"))]
        if choices and option("自动沉淀项目偏好、测试摘要和已验证的文件变更到个人库",bool(old)):
            for i,item in enumerate(choices,1):
                print(i,item["name"],item.get("path",item.get("server_id","")))
            number=input("写入目标序号 > ").strip()
            require(number.isdigit() and 1<=int(number)<=len(choices),"请选择个人库")
            root=input("仅授权此项目及子目录，填写绝对路径 > ").strip()
            capture=dict(root=root,target=choices[int(number)-1]["id"])
    hub.preferences(ids,notes,recall,mode,capture=capture)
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
    require(agent in AGENTS)
    if sys.platform.startswith("linux") and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        import shlex
        exe = Path(sys.argv[0]).resolve()
        command = shlex.quote(str(exe)) if exe.name=="kb-link" else "kb-link"
        if agent=="codeagent" and exe.name=="kb-link":
            # CAC may unpack the zipapp without the Unix executable bit.
            command = shlex.join([sys.executable, "-I", str(exe)])
        return dict(opened=False,command=command+" configure --terminal --agent "+agent)
    cmd = [sys.executable]
    if not getattr(sys,"frozen",False):
        if sys.flags.isolated:
            cmd.append("-I")
        cmd.append(str(Path(sys.argv[0]).resolve()))
    subprocess.Popen(cmd+["configure","--agent",agent,"--home",str(hub.root),"--runtime",str(hub.runtime)],
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),start_new_session=os.name!="nt")
    return dict(opened=True)
