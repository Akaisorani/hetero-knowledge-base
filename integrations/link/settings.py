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
        if hub.unavailable_centers:
            view["warning"]="部分服务器的联邦列表加载失败，请检查连接后刷新。 / Some federation lists could not load. Check the connection and refresh."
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


def terminal_capture(hub, items, ids):
    from portable import option, choose_indices
    old=hub.grants.get("capture",{})
    choices=[item for item in items if item["id"] in ids and
             (item["id"]=="local" or (item.get("personal") and item.get("write")))]
    if not choices:
        return None
    print("项目自动沉淀可选。关闭不影响检索和手动记忆。开启后可保存偏好、测试摘要及已验证的文件名和指纹。")
    if len(choices)==1:
        target=choices[0]
        if not option("自动沉淀到 "+target["name"]+" · "+target["description"],old.get("target")==target["id"]):
            return None
    else:
        if not option("开启项目自动沉淀",bool(old)):
            return None
        for i,item in enumerate(choices,1):
            print(i,item["name"],item["description"])
        default=[i for i,item in enumerate(choices,1) if item["id"]==old.get("target")]
        while True:
            hint=f"回车保留 {default[0]}" if default else "回车跳过"
            pick=choose_indices("写入一个目标序号（"+hint+"，0 跳过） > ",len(choices),default,True)
            if not pick:
                return None
            if len(pick)==1:
                target=choices[pick[0]-1]
                break
    default=old.get("root") or str(Path.cwd())
    print("只处理在指定项目及其子目录中发生的会话。此路径不改变检索范围，也不会把项目文件导入库。")
    while True:
        value=input(f"项目目录（回车使用 {default}，支持相对路径，0 跳过） > ").strip()
        if value=="0":
            return None
        try:
            root=Path(value or default).expanduser().resolve(strict=True)
            if root.is_dir() and root.parent!=root and (value or root!=Path.home().resolve()):
                return dict(root=str(root),target=target["id"])
        except (OSError,RuntimeError,ValueError):
            pass
        print("请指定已有的项目文件夹。不能选择磁盘根目录，主目录需要手动确认。")


def terminal(args):
    from portable import connect, option, choose_indices
    require(sys.stdin.isatty(),"请在自己的终端交互配置")
    if option("连接新服务器？",False):
        connect(args)
    hub = Hub(args.home,args.runtime,args.agent)
    items = configure_request(hub,dict(action="load"))["libraries"]
    if not items:
        print("还没有可选的知识库，未修改设置。")
        return
    numbers={item["id"]:i for i,item in enumerate(items,1)}
    for i,row in enumerate(items,1):
        desc=row["description"]
        if row.get("same_workspace_as"):
            desc+=f'（同第 {numbers[row["same_workspace_as"]]} 项，通常只选一个）'
        print(i,"[✓]" if row["enabled"] else "[ ]",row["name"],"·",desc)
    current=[i for i,row in enumerate(items,1) if row["enabled"]]
    picks=choose_indices("检索范围序号，用逗号分隔，回车保持现状，0 全不选 > ",len(items),current,True)
    ids=[items[n-1]["id"] for n in picks]
    recall = option("检索记忆",hub.recall)
    notes = option("允许写入个人记忆",hub.allow_notes)
    mode = "hybrid" if option("混合检索（关闭后只按关键词）",hub.prefs.get("mode","hybrid")=="hybrid") else "lexical"
    capture=terminal_capture(hub,items,ids) if args.agent=="codeagent" and notes else None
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
