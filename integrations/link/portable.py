"""Interactive enrollment. Neither secret is passed on the command line."""
from getpass import getpass
import sys

from urllib.parse import urlsplit
from hub import Hub, Problem, require, service_state


def choose_indices(prompt, count, default, allow_empty=False):
    while True:
        raw = input(prompt).strip().replace("，", ",")
        if not raw:
            return default
        if allow_empty and raw=="0":
            return []
        try:
            indices=list(dict.fromkeys(int(i) for i in raw.split(",")))
            if all(1 <= i <= count for i in indices):
                return indices
        except ValueError:
            pass
        print(f"请输入 1 到 {count} 之间的序号，多个用逗号分隔。")


def option(label, default):
    while True:
        answer = input(label+(" [Y/n] " if default else " [y/N] ")).strip().lower()
        if not answer:
            return default
        if answer in ("y","yes","是","n","no","否"):
            return answer in ("y","yes","是")
        print("请输入 y 或 n，回车使用默认值。")


def gateway_hint(hub, server_id):
    ident=server_id.replace(" ","").replace("-","").upper()
    state=service_state(hub.root)
    if ident and ident in (state.get("alias"),state.get("server_id")):
        return state.get("gateway")
    for source in hub.sources.values():
        if ident and source.get("server_id")==ident and source.get("url","").startswith("kb://"):
            return urlsplit(source["url"]).netloc


def gateway_prompt(default):
    value=input(f"网关地址 host:port（回车使用 {default or '默认网关'}，- 恢复默认） > ").strip()
    return None if value=="-" else value or default


def connect(args):
    require(sys.stdin.isatty(), "请在本机终端运行 kb-link join，勿将密钥发送给 Agent")
    print("连接知识库 · 已有身份请使用相同的用户名和身份密钥")
    hub = Hub(args.home, args.runtime,args.agent)
    ident=input("服务器 ID > ").strip()
    gateway=args.gateway
    if args.agent=="codeagent" and not gateway:
        gateway=gateway_prompt(gateway_hint(hub,ident))
    params=dict(server_id=ident, gateway=gateway, code=getpass("加入码 > ").strip())
    listing=account=proof=None
    while True:
        try:
            if listing is None:
                require(params["server_id"] and params["code"],"请填写服务器 ID 和加入码")
                found=hub.dispatch(dict(action="discover", **params), True)
                spaces=found["workspaces"]
                require(spaces,"服务器还没有共享知识库")
                for i, item in enumerate(spaces, 1):
                    print(i, item["name"], "服务器共享库", "读写" if item["write"] else "只读")
                picks=choose_indices("加入哪些知识库？输入序号，用逗号分隔，回车选全部 > ",
                                     len(spaces),range(1,len(spaces)+1))
                ids=[spaces[n-1]["workspace_id"] for n in picks]
                provide=False
                if found.get("federation")==1 and not args.agent and (hub.root/"mcp-server/access/devices.sqlite3").exists():
                    provide=option("向此中心所有成员提供本机已共享及以后共享的库？默认同步、禁止中心写入",False)
                listing=found
            if account is None:
                account=input("创建用户名（已有身份输入原用户名） > ").strip()
            if proof is None:
                proof=getpass("新用户直接回车，已有用户输入身份密钥 > ").strip()
            result=hub.dispatch(dict(action="enroll",username=account,provide=provide,ids=ids,
                                     proof=proof,**params),True)
            break
        except (Problem, OSError) as exc:
            print(str(exc) if isinstance(exc,Problem) else "连接失败，请检查网关和网络。")
            choices="1 网关、2 服务器 ID、3 加入码"
            if listing is not None:
                choices+="、4 用户名、5 身份密钥、6 重新选库"
            edit=input("只修改一项（"+choices+"），回车重试，q 取消 > ").strip().lower()
            if edit=="q":
                return
            if edit=="1":
                params["gateway"]=gateway_prompt(params["gateway"])
                proof=None
            elif edit=="2":
                params["server_id"]=input("服务器 ID > ").strip()
                proof=None
                params["code"]=getpass("新服务器的加入码 > ").strip()
            elif edit=="3":
                params["code"]=getpass("加入码 > ").strip()
            elif edit=="4":
                account=None
            elif edit=="5":
                proof=None
            if edit in ("1","2","3","6"):
                listing=None
    if result["recovery_key"]:
        print("身份密钥只显示一次，请保存在密码管理器中",result["recovery_key"])
    print("已加入所选知识库和自己的个人知识库。")
