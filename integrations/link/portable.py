"""Interactive enrollment. Neither secret is passed on the command line."""
from getpass import getpass
import sys

from hub import Hub, require


def connect(args):
    require(sys.stdin.isatty(), "请在本机终端运行 kb-link join，勿将密钥发送给 Agent")
    print("连接知识库 · 已有身份请使用相同的用户名和身份密钥")
    hub = Hub(args.home, args.runtime,args.agent)
    params = dict(server_id=input("服务器 ID > ").strip(), gateway=args.gateway,
                  code=getpass("加入码 > ").strip())
    listing=hub.dispatch(dict(action="discover", **params), True)
    spaces=listing["workspaces"]
    require(spaces, "服务器还没有共享知识库")
    for i, item in enumerate(spaces, 1):
        print(i, item["name"], "读写" if item["write"] else "只读")
    choices = input("加入哪些知识库？输入序号，用逗号分隔，直接回车选全部 > ").replace("，", ",").strip()
    picks = choices.split(",") if choices else range(1, len(spaces)+1)
    require(all(str(n).strip().isdigit() and 1<=int(n)<=len(spaces) for n in picks), "请选择列表内的序号")
    account = input("创建用户名（已有身份输入原用户名） > ").strip()
    proof = getpass("新用户直接回车，已有用户输入身份密钥 > ").strip()
    provide=False
    if listing.get("federation")==1 and not args.agent and (hub.root/"mcp-server/access/devices.sqlite3").exists():
        provide=input("向此中心所有成员提供本机已共享及以后共享的库？默认同步原件和索引，禁止反向写入 [y/N] > ").strip().lower()=="y"
    result = hub.dispatch(dict(action="enroll", username=account,provide=provide, ids=[spaces[int(n)-1]["workspace_id"] for n in picks],
                               proof=proof, **params), True)
    if result["recovery_key"]:
        print("身份密钥只显示一次，请保存在密码管理器中",result["recovery_key"])
    print("已加入所选知识库和自己的个人知识库。")
