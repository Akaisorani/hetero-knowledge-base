"""Client-side knowledge federation. No search result ever becomes an upstream query."""
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid


HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
AGENTS = ("codex", "claude", "dsh", "codeagent")
LIMIT = 2 << 20


class Problem(Exception):
    pass


def require(condition, reason="请求无效"):
    if not condition:
        raise Problem(reason)


def protect(data, decrypt=False):
    if os.name != "nt":
        return data
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(data)
    src, dst = Blob(len(data), ctypes.addressof(buf)), Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise Problem("当前系统用户无法读取连接凭据")
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def save(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(protect(encode(data)))
    try:
        for delay in (0,.02,.06,.15,.3):
            if delay:
                time.sleep(delay)
            try:
                os.replace(f.name,path)
                return
            except PermissionError:
                continue
        raise Problem("连接设置被其他程序占用，请稍后再试")
    finally:
        Path(f.name).unlink(missing_ok=True)


USERNAME_HINT = ("用户名需为 1–48 个字符，可用中英文等字母、数字、空格和 - _ . / "
                 "Use 1–48 letters, numbers, spaces, hyphens, underscores or periods.")


def enrollment_name(value, existing=False):
    name = value.strip().lower() if isinstance(value, str) else ""
    # Older cloud accounts also allowed printable punctuation (e.g. email addresses).
    require(1 <= len(name) <= 48 and name.isprintable()
            and (existing or all(c.isalnum() or c in "-_. " for c in name)), USERNAME_HINT)
    return name


def check_response(path, status, raw, body):
    if status == 200:
        return
    try:
        code = json.loads(raw[:4096]).get("error")
    except (ValueError, AttributeError, TypeError):
        code = None
    # Only render known reasons. Never display arbitrary remote response bodies.
    if code == "version_mismatch":
        raise Problem("连接协议版本不匹配，请更新较旧的一端。 / Protocol mismatch. Update the older client or server.")
    if path == "/v1/enroll":
        if code == "invalid_username":
            raise Problem(USERNAME_HINT)
        if code == "invalid_recovery_key":
            raise Problem("身份密钥格式错误，请重新复制完整密钥。 / Invalid identity key format. Copy the complete key.")
        if status == 409:
            raise Problem("此用户名已登记，请输入身份密钥或换一个用户名。 / Username taken. Enter the identity key or choose another name.")
        if status in (400, 422):
            if " " in body.get("username", "") and not body.get("recovery_key"):
                raise Problem("服务器拒绝了加入请求，旧版服务器可能不支持空格。请更新服务器或改用不含空格的用户名。 / "
                              "Enrollment rejected. Older servers may require a name without spaces. Update the server or remove spaces.")
            raise Problem("加入参数有误，请检查用户名、身份密钥和所选知识库。 / Check the username, identity key and selected libraries.")
    if path == "/v1/admin" and status == 409:
        raise Problem("云端版本或库名冲突，请刷新后再试。 / Version or library name conflict. Refresh and retry.")
    raise Problem({
        400: "请求参数有误 / Invalid request parameters",
        401: "设备凭据已失效，请重新连接 / Device credentials expired or revoked. Reconnect",
        403: "请核对加入码、身份密钥或访问权限 / Check the join code, identity key or permissions",
        404: "远端资源不存在 / Remote resource not found",
        408: "远端请求超时 / Remote request timed out",
        409: "远端数据冲突，请刷新后重试 / Remote conflict. Refresh and retry",
        429: "服务器繁忙，请稍后重试 / Server busy. Retry later",
        503: "远端服务暂不可用 / Remote service temporarily unavailable",
    }.get(status, f"远端请求失败 / Remote request failed (HTTP {status})"))


def fetch(url, path, token, body=None, host=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               **({"Authorization":"Bearer "+token} if token else {})}
    if host:
        headers.update({"X-Heterokb-Host": str(uuid.UUID(host)), "X-Heterokb-Version": "1"})
    if url.startswith("kb://"):
        import network
        msg=network.request(url,path,headers,body)
        check_response(path, msg["status"], msg.get("body",""), body)
        return json.loads(msg["body"])
    from join import endpoint
    conn=endpoint(url)
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else encode(body), headers)
        reply = conn.getresponse()
        if reply.status != 200:
            check_response(path, reply.status, reply.read(4096), body)
        raw = reply.read(LIMIT+1)
        require(len(raw) <= LIMIT, "响应过大")
        return json.loads(raw)
    finally:
        conn.close()


def compatibility(info):
    api = info.get("api_version")
    app = info.get("app_version")
    if not isinstance(app, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", app):
        app = None
    if api is None:
        return dict(state="legacy", version=app)
    if type(api) is not int or not 0 < api < 1000000:
        return dict(state="unknown", version=app)
    return dict(state="compatible" if api == 1 else "incompatible", version=app, api=api)


def peer_versions(sources):
    def inspect(pair):
        url, host = pair
        try:
            info = fetch(url, "/v1/info", "")
            if info["host_id"] != host:
                return dict(state="identity")
            return compatibility(info)
        except Exception:
            return dict(state="unreachable")

    keys = {k: (s["url"], s["host_id"]) for k, s in sources.items()}
    servers = list(dict.fromkeys(keys.values()))
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        states = dict(zip(servers, pool.map(inspect, servers)))
    return {k: states[pair] for k, pair in keys.items()}


def binding(code, route):
    return hmac.digest(code.encode("ascii"), b"HeteroKB invitation v1/"+route.encode("ascii"), "sha256").hex()


def service_state(home):
    try:
        value = json.loads((home/"sharing-status.json").read_bytes())
        if time.time() - value["updated"] < 5:
            return value
    except (ValueError, OSError, KeyError):
        pass
    return {}


def worker(exe, args, body=None):
    result = subprocess.run([str(exe), *args], input=body or b"", capture_output=True,
                            timeout=45, creationflags=HIDDEN)
    require(result.returncode == 0, "本地操作失败，请检查知识库、共享状态及权限")
    return result.stdout


def center_call(src,op,args=None):
    return fetch(src["url"],"/v1/federation",src["token"],
                 dict(op=op,key=src.get("federated"),args=args or {}),src["host_id"])


def invoke(source, name, args):
    if name=="get_evidence" and args["object_id"].startswith("memory:link-"):
        data=center_call(source,"notes",args)
        require(data,"引用不可用")
        return data[0]
    if source.get("federated"):
        require(name in ("search_knowledge","recall_memories","get_evidence"),"联邦库不接受直接写入")
        if name=="recall_memories":
            return dict(citations=[])
        data=center_call(source,"query",args)
        if name=="get_evidence":
            require(data,"引用已过期")
            return data[0]
        return dict(citations=data)
    msg = dict(jsonrpc="2.0", method="tools/call", id=2, params=dict(name=name, arguments=args))
    if "profile" in source:
        init = dict(jsonrpc="2.0", method="initialize", id=1, params=dict(protocolVersion="2025-11-25"))
        ack = dict(jsonrpc="2.0", method="notifications/initialized")
        with subprocess.Popen([source["bridge"], "--profile", source["profile"]], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=HIDDEN) as child:
            timeout=threading.Timer(45,child.kill)
            timeout.start()
            try:
                child.stdin.write(encode(init)+b"\n")
                child.stdin.flush()
                require(json.loads(child.stdout.readline(LIMIT)).get("id")==1)
                child.stdin.write(encode(ack)+b"\n"+encode(msg)+b"\n")
                child.stdin.flush()
                response=json.loads(child.stdout.readline(LIMIT))
            finally:
                timeout.cancel()
                child.stdin.close()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
    else:
        response = fetch(source["url"], "/mcp", source["token"], msg)
    result = response.get("result", {})
    require(not result.get("isError") and "structuredContent" in result, "操作未获授权、证据已失效或索引不可用")
    return result["structuredContent"]


def preview(item):
    return str(item.get("excerpt") or item.get("text") or item.get("title") or "")[:1800]


def recall_policy(query, libraries):
    """Fetch more for multiple facets. Transport bounds apply per request only."""
    facets = len(re.findall(r"对比|比较|分别|各自|以及|变化|原因|证据|所有|汇总|趋势|[?？;；、]|\b(?:and|versus|compare|across|changes|all|why|timeline)\b",query,re.I))
    terms = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]",query,re.I)
    breadth = 1 + facets + len(terms)//12
    return min(30, 5+4*breadth), min(24000, 2300*breadth+900*libraries), breadth


def select_evidence(ranked, query, budget, breadth):
    if not ranked:
        return []
    # Preserve a strong first match. Extra libraries compete on relevance, not
    # presence alone. Stop near the score cliff or when contexts are repetitive.
    floor=ranked[0][0]*max(.23,.61-.1*(breadth-1))
    exact=query.strip().casefold()
    focused=breadth==1 and exact in ranked[0][1]["excerpt"].casefold()
    picked, seen, covered=[], set(), set()
    for score,row in ranked:
        text=" ".join(row["excerpt"].casefold().split())
        if not text or (row["library"],text) in seen:
            continue
        # Keep a competitive first result from another authorized library.
        alternative=row["library"] not in covered and score>=ranked[0][0]*.45
        if not alternative and not row.get("via") and not row.get("reference") and picked and (score<floor or (focused and exact not in text)):
            continue
        cost=len(text.encode())+116
        if picked and cost>budget:
            continue
        seen.add((row["library"],text))
        covered.add(row["library"])
        picked.append(row)
        budget-=cost
    return picked


def lookup(source, query, scope, mode, candidates, focus=None):
    results, warnings = [], []
    if source.get("federated"):
        if source["status"]!="synced":
            warnings.append({"offline":"来源离线，使用最后同步的版本","syncing":"同步中，在线补查","partial":"同步未完成，仅检索已校验的文件",
                             "paused":"暂停同步","live":"仅在线查询"}[source["status"]])
    if source.get("personal") and scope=="documents":
        return [],[]
    if scope != "memory" and not source.get("personal"):
        if focus:
            hits = invoke(source, "search_knowledge", dict(query=query, retrieval_mode="guided",
                          graph=True, limit=candidates, focus_object=focus))
        elif mode in ("vision", "multimodal"):
            hits = invoke(source, "search_knowledge", dict(query=query, retrieval_mode=mode, graph=True, limit=candidates))
            # Older servers can ignore retrieval_mode. Do not present plain
            # keyword results as image matches.
            if mode == "vision":
                require(all((h.get("retrieval") or {}).get("relation") == "VISUAL_MATCH"
                            for h in hits["citations"]), "该知识库不支持画面检索")
        else:
            try:
                hits = invoke(source, "search_knowledge", dict(query=query, retrieval_mode=mode, graph=True, limit=candidates))
                if mode=="vector" and source.get("federated"):
                    require(all((h.get("retrieval") or {}).get("relation")=="VECTOR_MATCH" for h in hits["citations"]))
            except Exception:
                if mode=="vector":
                    raise
                try:
                    hits = invoke(source, "search_knowledge", dict(query=query, retrieval_mode="lexical",graph=False,limit=candidates))
                    warnings.append("仅关键词检索")
                except Exception:
                    # A newly created team library can hold contributions before
                    # its first document generation exists. Recheck the grant.
                    if not source.get("center") or source.get("federated") or scope=="documents":
                        raise
                    results.extend(center_call(source,"notes",dict(query=query)))
                    return results,["文档索引不可用，已查询关联记忆"]
        results.extend(h for h in hits["citations"] if scope != "documents"
                       or not str(h.get("object_id","")).startswith("memory:"))
    if scope != "documents":
        try:
            data = invoke(source,"recall_memories",dict(query=query, limit=candidates))
            results.extend(data["citations"])
        except Exception:
            if scope == "memory" and not source.get("center"):
                raise
            warnings.append("记忆不可用")
        if source.get("center"):
            try:
                results.extend(center_call(source,"notes",dict(query=query)))
            except Exception:
                if scope=="memory" and not results:
                    raise
                warnings.append("关联记忆不可用")
    return results, warnings


def parallel_reads(sources, read):
    """Allow four in-flight reads per center, with eight workers across centers."""
    if not sources:
        return {}
    from collections import deque
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    # Import once before a cold zipapp starts several transport threads.
    if any(src.get("url","").startswith("kb://") for src in sources.values()):
        __import__("network")
    queues = {}
    for key, src in sources.items():
        host = src.get("host_id") or src.get("url")
        queues.setdefault(host, deque()).append(key)
    jobs, pending = {}, {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        def start(host):
            key = queues[host].popleft()
            job = jobs[key] = pool.submit(read, key, sources[key])
            pending[job] = host

        # Schedule one per host before filling spare lanes. Never occupy a
        # worker waiting for a fifth connection to the same busy server.
        for _ in range(4):
            for host, queue in queues.items():
                if queue:
                    start(host)
        while any(queues.values()):
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for job in finished:
                host = pending.pop(job)
                if queues[host]:
                    start(host)
    # Progress is live. Ranking and per-library errors retain selection order.
    return {key:jobs[key] for key in sources}


def expand_graph(sources,ranked,warnings,errors,focus,progress=None):
    # Never send IDs to another host, an origin node or a personal library.
    groups={}
    for key,src in sources.items():
        if src.get("federated") and src.get("status") in ("synced","offline") and key not in errors:
            groups.setdefault(src["host_id"],[]).append(key)
    requests={}
    for keys in groups.values():
        roots=sorted(((s,h) for s,h in ranked if h["library"] in keys and
                      not h["object_id"].startswith("memory:") and
                      (not focus or h["object_id"]==focus)),key=lambda pair:-pair[0])
        if not roots:
            continue
        score=roots[0][0]
        seeds=[[h["library"],h["object_id"],h["file_version"]] for s,h in roots[:4] if s>=score*.8]
        requests[keys[0]]=(score,dict(libraries=keys,seeds=seeds))
    def traverse(first, src):
        if progress:
            progress("graph", first)
        return center_call(src,"traverse",requests[first][1])
    replies=parallel_reads({key:sources[key] for key in requests}, traverse)
    for first,reply in replies.items():
        score,request=requests[first]
        keys=request["libraries"]
        try:
            results=reply.result()
            for item in results:
                lib=item["library"]
                r=item["retrieval"]
                require(lib in keys and r["root_library"] in keys and
                        all(step[k] in keys for step in r["path"] for k in ("from_library","to_library","evidence_library")))
                pair=(lib,item["object_id"])
                prior=next((p for p in ranked if (p[1]["library"],p[1]["object_id"])==pair),None)
                if prior:
                    if prior[1]["file_version"]!=item["file_version"]:
                        continue
                    if prior[1].get("retrieval",{}).get("channels"):
                        r["channels"]=prior[1]["retrieval"]["channels"]
                    ranked.remove(prior)
                hit=dict(item,name=sources[lib]["name"],visibility=None,rank=len(ranked)+1)
                ranked.append((max(score*(.78**r["depth"]),prior[0] if prior else 0),hit))
        except Exception:
            warnings.setdefault(first,[]).append("联邦图谱不可用")


def citation_location(item):
    # Only forward locations already disclosed by the source, never infer
    # a filename from a private path when the source withheld it.
    location = {k:item[k] for k in ("page","start_line","end_line")
                if type(item.get(k)) is int and item[k] > 0}
    name = item.get("file_name")
    if isinstance(name,str) and name:
        location["file_name"] = name.replace("\\","/").rsplit("/",1)[-1]
    return location


def search(sources, args, progress=None):
    query = args["query"].strip()
    require(0 < len(query) <= 4096)
    if any("profile" not in source for source in sources.values()):
        require(not re.search(r"(?i)(bearer\s+[\w.-]{12,}|(?:password|token|api[_ -]?key|密码|密钥)\s*[:=]|身份证号|我叫|我住在|[a-f0-9]{48,})",query),
                "搜索词可能涉及个人信息，请改用本地检索或删去敏感内容")
    mode = args.get("mode", "hybrid")
    require(mode in ("lexical","vector","hybrid","prepared","guided","contextual","vision","multimodal"))
    focus = args.get("focus_object")
    if focus:
        require(len(sources) == 1 and args.get("scope") == "documents")
    scope = args.get("scope", "all")
    if mode in ("vision","multimodal"):
        scope = "documents"
    require(scope in ("all","documents","memory"))
    terms = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]",query.lower()))
    ranked, errors, warnings = [], [], {}
    candidates, budget, breadth = recall_policy(query, len(sources))
    limit = args.get("limit")
    if limit is not None:
        require(type(limit) is int and limit > 0)
        candidates = min(30, max(limit, candidates))
    # Each source receives exactly the user's query. Never forward local snippets, memory or IDs.
    def query_library(key, src):
        if progress:
            progress("searching", key)
        try:
            result = lookup(src, query, scope, mode, candidates, focus)
        except Exception:
            if progress:
                progress("failed", key)
            raise
        if progress:
            progress("done", key)
        return result

    for key, future in parallel_reads(sources,query_library).items():
        try:
            items, notes = future.result()
            if notes:
                warnings[key] = notes
            seen = set()
            for i, item in enumerate(items):
                oid = item.get("object_id")
                rev = item.get("file_version") or item.get("source",{}).get("version")
                if not oid or not rev or (oid,rev) in seen:
                    continue
                seen.add((oid,rev))
                text = preview(item)
                if not text and str(oid).startswith("file-"):
                    continue
                score = 1/(4+i) + 0.18*sum(t in text.lower() for t in terms)/max(1,len(terms))
                hit = dict(library=key, name=sources[key]["name"],
                           object_id=oid,file_version=rev,excerpt=text,
                           visibility=item.get("visibility"),rank=i+1,**citation_location(item))
                if oid.startswith("memory:link-"):
                    hit.update({k:item[k] for k in ("author","relation","reference","created","title")})
                if args.get("_desktop") or sources[key].get("federated"):
                    for field in ("kind","retrieval","visual"):
                        if field in item:
                            hit[field] = item[field]
                ranked.append((score,hit))
        except Exception:
            errors.append(key)
    if mode in ("guided","prepared","contextual","hybrid") and scope!="memory" and args.get("graph",True):
        expand_graph(sources,ranked,warnings,errors,focus,progress)
    # Only a public, syntactically bounded issue number can trigger a follow-up.
    # Direction is always remote -> personal, never the reverse. No extra writes.
    if "local" in sources and scope != "memory" and mode not in ("vision","multimodal") and "local" not in errors:
        have_local = {(item["object_id"],item["file_version"]) for _,item in ranked if item["library"]=="local"}
        anchors = dict.fromkeys(code for _,item in ranked if item["library"]!="local"
            and ":" not in item["object_id"] and item["excerpt"]
            for code in re.findall(r"\b[A-Z]{2,9}-[1-9][0-9]{1,7}\b",item["excerpt"])
            if code not in query)
        if anchors:
            anchor=next(iter(anchors))
            if progress:
                progress("supplement", "local")
            try:
                extra=invoke(sources["local"],"search_knowledge",dict(query=anchor,retrieval_mode="lexical",graph=False,limit=3))
                for row in extra["citations"]:
                    oid,rev=row.get("object_id"),row.get("file_version")
                    if not oid or not rev or ":" in oid or (oid,rev) in have_local or anchor not in preview(row):
                        continue
                    ranked.append((0.08,dict(library="local",name=sources["local"]["name"],object_id=oid,
                        file_version=rev,excerpt=preview(row),visibility=None,via=anchor,rank=1,**citation_location(row))))
                    break
            except Exception:
                warnings.setdefault("local",[]).append("未完成本地补查")
    if scope=="all":
        # A correction need not repeat the search terms. Send only public IDs
        # back to their own center, and only to selected contribution stores.
        lookups={}
        for key,src in sources.items():
            if not src.get("center") or key in errors:
                continue
            refs={(s["federated"],hit["object_id"],hit["file_version"]):score
                  for score,hit in ranked for s in [sources[hit["library"]]]
                  if s.get("federated") and s["host_id"]==src["host_id"] and not hit["object_id"].startswith("memory:")}
            if refs:
                lookups[key]=refs
        if lookups and progress:
            progress("notes", next(iter(lookups)) if len(lookups)==1 else None)
        # Overlap independent reads, but keep the same stable tie-breaking order.
        def read_notes(key,src):
            return center_call(src,"notes",dict(refs=list(lookups[key])[:64]))
        replies=parallel_reads({key:sources[key] for key in lookups}, read_notes)
        for key,reply in replies.items():
            refs=lookups[key]
            src=sources[key]
            try:
                related=reply.result()
                for row in related:
                    ref=row["reference"]
                    score=refs[ref["workspace_id"],ref["object_id"],ref["file_version"]]
                    ranked=[p for p in ranked if (p[1]["library"],p[1]["object_id"])!=(key,row["object_id"])]
                    ranked.append((score*.99,dict(row,library=key,name=src["name"],excerpt=preview(row),rank=1)))
            except Exception:
                warnings.setdefault(key,[]).append("关联记忆不可用")
    if progress:
        progress("merge")
    ranked.sort(key=lambda pair:-pair[0])
    if limit is None:
        chosen=select_evidence(ranked,query,budget,breadth)
        return dict(citations=chosen, unavailable=errors, warnings=warnings,
                    adaptive=True, more_candidates=len(chosen)<len(ranked),
                    searched=[k for k in sources if k not in errors])
    # Give each reachable library a first result before filling the remaining budget.
    first, rest, used = [], [], set()
    for _, item in ranked:
        (rest if item["library"] in used else first).append(item)
        used.add(item["library"])
    ordered=(first+rest)
    # Keep the best direct match even for a one-item budget.
    if limit==1 and ranked:
        ordered=[ranked[0][1]]
    return dict(citations=ordered[:limit], unavailable=errors, warnings=warnings,
                searched=[k for k in sources if k not in errors])


def evidence(source, args):
    return invoke(source,"get_evidence",dict(object_id=args["object_id"], file_version=args["file_version"]))


def answer_evidence(group, hits):
    """Only resolve object identities, never accept excerpts from the webview."""
    require(1 <= len(hits) <= 24)
    refs = []
    for value, version in hits:
        require(value.startswith("linked:") and type(version) is int and version > 0)
        key, oid = json.loads(value[len("linked:"):])
        require(key in group and isinstance(oid, str) and 0 < len(oid) <= 160,
                "检索范围已变化，请重新检索")
        refs.append((group[key], dict(object_id=oid, file_version=version)))

    def read(index, source):
        ref = refs[index][1]
        item = evidence(source, ref)
        require(item.get("object_id") == ref["object_id"] and
                item.get("file_version") == ref["file_version"], "引用版本已变化，请重新检索")
        return (item.get("excerpt") or item.get("text") or "")[:1600]

    replies = parallel_reads({i:src for i,(src,_) in enumerate(refs)}, read)
    return dict(texts=[reply.result() for reply in replies.values()])


def proposal(source, args):
    # Only a verified public document may supply the text. No personal text or agent-generated field.
    require("profile" not in source and not source.get("personal") and source["write"] and ":" not in args["object_id"],
            "仅可从可写共享库的普通原文提取")
    quote = preview(evidence(source,args)).strip()[:420]
    require(quote and not re.search(r"(?i)(password|secret|api[_ -]?key|token|bearer|密码|密钥|身份证|私钥|我叫|我住|我喜欢|@|1[3-9]\d{9}|[a-f0-9]{32,})", quote),
            "可能含有个人或敏感信息，请人工核对")
    digest = hashlib.sha256(encode([source["id"],args["object_id"],args["file_version"],quote])).hexdigest()
    return dict(quote=quote, digest=digest)


def publish(source,args):
    item = proposal(source,args)
    require(args.get("confirmed") == item["digest"],"原文已变化，请重新核对")
    rid = "shared-"+item["digest"][:32]
    ref = {k:args[k] for k in ("object_id","file_version")}
    return invoke(source,"apply_knowledge_change",dict(kind="memory.put", visibility="project",
                  title=item["quote"][:60],text=item["quote"],memory_kind="verification",
                  evidence=[ref],record_id=rid,expected_revision=0,idempotency_key=rid))


def library_id(path):
    return "lib-"+hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()[:18]


def same_workspaces(root, sources, grants=()):
    """Use registry paths and stable identities, never labels, to match local copies."""
    import sqlite3
    from contextlib import closing
    local = [s for s in sources if s.get("local")]
    registry = root / "mcp-server/access/devices.sqlite3"
    if not local or not registry.is_file():
        return {}
    try:
        path = registry.resolve()
        if str(path).startswith("\\\\?\\") and str(path)[5:7] == ":\\":
            path = Path(str(path)[4:])
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.2)) as db:
            shares = {(host,workspace):folder
                      for host,workspace,folder in db.execute(
                          "SELECT hosts.identity, shares.id, shares.root FROM hosts CROSS JOIN shares WHERE hosts.id=1")}
    except (sqlite3.Error, OSError, ValueError):
        return {}
    # Center.attach has used this identity since federation v1. No new server
    # fields are needed, and a matching library on someone else's PC stays distinct.
    principals = {(s.get("host_id"), s.get("username")):s["workspace_id"][8:]
                  for s in grants if s.get("personal") and s.get("workspace_id","").startswith("private:")}
    replicas = {}
    pairs = {}
    for src in sources:
        if src.get("local") or src.get("personal"):
            continue
        host = src.get("host_id")
        if src.get("federated"):
            account = (host, src.get("username"))
            principal = principals.get(account)
            if not principal or not host:
                continue
            if account not in replicas:
                replicas[account] = {
                    "fed-"+hashlib.sha256(encode([host, principal, origin, sid])).hexdigest()[:40]:path
                    for (origin,sid),path in shares.items()
                }
            folder = replicas[account].get(src["id"])
        else:
            folder = shares.get((host,src.get("workspace_id")))
        if not folder:
            continue
        for entry in local:
            # The server may store a Windows extended-length path for this directory.
            try:
                if os.path.samefile(folder, entry["path"]):
                    pairs[src["id"]] = entry["id"]
                    pairs[entry["id"]] = src["id"]
                    break
            except (OSError, ValueError):
                continue
    return pairs


def describe_library(item):
    """The enrollment account is not necessarily the publisher."""
    if item.get("local"):
        parts = ["本机库", item.get("path")]
    else:
        if item.get("personal"):
            parts = ["个人库"]
        elif item.get("federated"):
            provider, sep, _ = item["name"].partition(" · ")
            parts = ["联邦子库", "提供者 "+provider if sep else None]
        else:
            parts = ["中心共享库" if item.get("center") else "服务器共享库"]
        if item.get("server_id"):
            parts.append("服务器 "+item["server_id"])
        if item.get("username"):
            parts.append("登录账号 "+item["username"])
        parts.append("可写" if item.get("write") else "只读")
        if item.get("status"):
            parts.append({"partial":"仅部分数据可用","offline":"源端离线","synced":"已同步",
                          "live":"在线","syncing":"同步中","paused":"同步暂停"}.get(item["status"],item["status"]))
    if item.get("same_workspace_as"):
        parts.append("同一库的另一入口")
    return " · ".join(p for p in parts if p)


class Hub:
    def __init__(self, root, runtime, agent=None):
        self.agent=agent
        self.progress=None
        self.root = Path(root)
        self.runtime = Path(runtime)
        self.path = self.root/"knowledge-links.bin"
        self.data = {"sources":{}, "local":True}
        if self.path.exists():
            if os.name != "nt":
                require(not self.path.stat().st_mode & 0o077)
            self.data = json.loads(protect(self.path.read_bytes(),True))
        self.sources = self.data["sources"]
        for source in self.sources.values():
            if source.get("url", "").startswith("kb://akaisora.tech:38763/"):
                from network import DEFAULT
                source["url"] = "kb://" + DEFAULT + "/" + source["url"].split("/", 3)[3]
        self.local = self.root/"agent-connection.json"
        self.grants=self.data.get("agents",{}).get(agent,{})
        self.filters=self.data.get("filters",{}).get(agent,{})
        self.prefs={**self.grants,**{key:self.filters[key] for key in ("mode",) if key in self.filters}}
        self.prefs.pop("limit",None)
        for key in ("notes","recall"):
            self.prefs[key]=self.grants.get(key,True) and self.filters.get(key,True)
        self.allow_notes=self.prefs.get("notes",True)
        self.recall=self.prefs.get("recall",True)
        self.children=None
        self.local_copies={}
        self.unavailable_centers=[]

    def federation(self, manage=False):
        # The user's settings page can enumerate connected centers even when
        # the agent currently searches only local libraries or a single child.
        if manage or self.children is None:
            self.children={}
            self.local_copies={}
            self.unavailable_centers=[]
            candidates={}
            ordered=sorted(self.sources.values(),key=lambda s:not self.authorized(s))
            for position,src in enumerate(ordered):
                host=src.get("host_id")
                if not src.get("center") or src.get("personal"):
                    continue
                selected=self.authorized(src)
                explicit=self.grants.get("children",{}).get(src["id"],[])
                if self.agent and not selected and not explicit and (
                        not manage or src.get("agent_only") not in (None, self.agent)):
                    continue
                candidates.setdefault(host,[]).append((position,src,selected,explicit))

            def directory(host,_):
                # Try alternate grants only after the preceding one fails.
                for position,src,selected,explicit in candidates[host]:
                    if self.progress:
                        self.progress("directory", src["id"])
                    try:
                        listing=center_call(src,"list")
                    except Exception:
                        continue
                    return position,src,selected,explicit,listing

            replies=parallel_reads({host:rows[0][1] for host,rows in candidates.items()}, directory)
            # A successful fallback can occur later than another center's
            # primary in the original order. Preserve that order on merge.
            listings=[]
            for host,reply in replies.items():
                result=reply.result()
                if result is not None:
                    listings.append(result)
                elif manage:
                    self.unavailable_centers.append(host)
            for _,src,selected,explicit,listing in sorted(listings,key=lambda row:row[0]):
                for lib in listing:
                    key=lib["workspace_id"]
                    require(re.fullmatch("fed-[a-f0-9]{40}",key))
                    if self.agent and not manage and not selected and key not in explicit:
                        continue
                    # Never let a remote directory supply executable/profile, URL or credential fields.
                    self.children[key]=dict(src,id=key,workspace_id=key,federated=key,parent_id=src["id"],
                                            name=lib["name"],sync=lib["sync"],status=lib["status"],
                                            updated=lib["updated"],write=lib["write"] is True,
                                            enabled=key not in self.data.get("hidden_federated",[]))
            if self.children:
                local=self.local_list()
                pairs=same_workspaces(self.root,[*local.values(),*self.children.values()],self.sources.values())
                self.local_copies={key:local[pairs[key]] for key in self.children if key in pairs}
        return self.children

    def scope_key(self,source):
        if source.get("local"):
            return library_id(source["path"])
        return source["id"]

    def library_views(self, sources, trusted=False):
        pairs = same_workspaces(self.root, sources, self.sources.values())
        items = []
        for src in sources:
            item = {k:v for k,v in src.items() if k in (
                "id","name","username","write","enabled","workspace_id","device_id","personal","server_id",
                "local","center","federated","sync","updated","status","parent_id") or trusted and k=="path"}
            item["type"] = ("local" if src.get("local") else "personal" if src.get("personal") else
                            "federated" if src.get("federated") else "shared")
            if src["id"] in pairs:
                item["same_workspace_as"] = pairs[src["id"]]
            item["description"] = describe_library(item)
            items.append(item)
        return items

    def selected(self,source):
        if not self.authorized(source) or self.scope_key(source) in self.filters.get("excluded",[]):
            return False
        key=source["id"]
        local=self.local_copies.get(key)
        if local is None:
            return True
        if self.agent:
            # A local alias is not a grant. Never silently expand a host's scope.
            return (not self.authorized(local) or key in self.grants.get("ids",[])
                    or key in self.filters.get("included",[]))
        return key in self.data.get("selected_federated",[])

    def authorized(self,source):
        if source.get("federated"):
            if not self.agent:
                return source["enabled"]
            if "ids" in self.grants:
                return source["id"] in self.grants["ids"] and source["enabled"]
            return (source["enabled"] and self.authorized(self.sources[source["parent_id"]])
                    and source["id"] not in self.grants.get("hidden_federated",[]))
        if self.agent:
            ids=self.grants.get("ids")
            if ids is not None:
                return self.scope_key(source) in ids
            if source.get("agent_only"):
                return source["agent_only"]==self.agent
            if source.get("local"):
                return source["id"]=="local"
        if source.get("local") and self.scope_key(source) not in self.data.get("choices",{}):
            if any(item["id"]==source["id"] for item in self.local_copies.values()):
                return True
        return source["enabled"]

    def preferences(self,ids,notes,recall,mode,limit=None,*,capture=None):
        require(self.agent in AGENTS,"请选择宿主")
        items={i["id"]:i for i in [*self.sources.values(),*self.local_list(True).values(),*self.federation(manage=True).values()]}
        require(isinstance(ids,list) and all(i in items for i in ids),"知识库已变化，请刷新")
        require(mode in ("hybrid","lexical") and type(notes)==type(recall)==bool)
        self.prefs=dict(ids=[self.scope_key(items[i]) for i in ids],notes=notes,recall=recall,mode=mode)
        previous=self.grants.get("capture",{})
        paused_capture = not self.filters.get("capture_enabled",True)
        if capture:
            require(self.agent=="codeagent" and notes and isinstance(capture,dict),
                    "自动沉淀需允许写入个人记忆")
            target=capture.get("target")
            require(target in ids and (target=="local" or (items[target].get("personal") is True
                    and items[target].get("write") is True)),
                    "请选择已勾选的本机库或远端个人库")
            root=Path(capture.get("root","")).expanduser()
            require(root.is_absolute() and root.is_dir() and root.resolve().parent!=root.resolve(),
                    "请填写已存在的项目目录绝对路径，不能使用磁盘根目录")
            grant=dict(root=str(root.resolve()),target=target,scope=self.scope_key(items[target]))
            grant["id"]=(previous["id"] if all(previous.get(k)==v for k,v in grant.items())
                         else uuid.uuid4().hex)
            self.prefs["capture"]=grant
        self.prefs["children"]={}
        for key in ids:
            if items[key].get("federated"):
                self.prefs["children"].setdefault(items[key]["parent_id"],[]).append(key)
        self.prefs["hidden_federated"]=list((set(self.grants.get("hidden_federated",[]))|set(self.federation()))-set(ids))
        self.data.setdefault("agents",{})[self.agent]=self.grants=self.prefs
        self.data.get("filters",{}).pop(self.agent,None)
        self.filters={}
        if paused_capture and self.prefs.get("capture")==previous:
            self.data.setdefault("filters",{})[self.agent]=self.filters={"capture_enabled":False}
        save(self.path,self.data)
        if self.agent=="codeagent" and previous and previous!=self.prefs.get("capture"):
            from codeagent_capture import discard
            discard(self.root,previous)
        return dict(ok=True)

    def local_list(self, manage=False):
        if not manage and (self.root/"host-access-paused").exists():
            return {}
        result={}
        current=None
        if self.local.is_file():
            data=json.loads(self.local.read_bytes())
            current=Path(data["data_dir"]).resolve()
        for key,item in self.data.get("locals",{}).items():
            if current and Path(item["path"]).resolve()==current:
                continue
            if (Path(item["path"])/".knowledge-workspace").is_file():
                result[key]=item
        if current and (current/".knowledge-workspace").is_file():
            known=next((l for l in self.data.get("locals",{}).values() if Path(l["path"]).resolve()==current),None)
            result["local"]=dict(id="local",name=known["name"] if known else ("默认知识库" if current.name=="knowledge" else current.name),
                path=str(current),profile=str(self.local),enabled=self.data.get("choices",{}).get(library_id(current),True),local=True)
        return result

    def enabled(self):
        group={k:v for k,v in self.sources.items() if self.selected(v)}
        group.update({k:v for k,v in self.federation().items() if self.selected(v)})
        for key,item in self.local_list().items():
            if self.selected(item):
                binary="kb-agent-bridge.exe" if os.name=="nt" else "kb-agent-bridge"
                engine=self.runtime/binary
                if not engine.is_file():
                    profile=json.loads(Path(item["profile"]).read_bytes())
                    engine=Path(profile["kb_path"]).with_name(binary)
                    require(engine.is_absolute(), "本机知识库引擎路径无效")
                group[key]=dict(item,bridge=str(engine))
        return group

    def register(self,a):
        local=self.data.setdefault("locals",{})
        name=a.get("name","").strip()
        if a["action"]=="new":
            require(name and len(name)<=40,"请填写知识库名称")
            engine=self.runtime/("kb.exe" if os.name=="nt" else "kb")
            require(engine.is_file(),"新建知识库需要本机引擎，远端请联系管理员")
            require(name.isprintable() and not re.search(r'[<>:"/\\|?*]',name) and not name.endswith(".")
                    and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?",name),"请使用合法的文件夹名称")
            parent = Path(a.get("parent") or self.root/"libraries")
            require(parent.is_absolute(),"请使用完整的存储路径")
            parent=parent.resolve()
            require(not any((base/".knowledge-workspace").exists() for base in (parent,*parent.parents)),"不能在其他知识库内新建")
            require((self.root/"mcp-server").resolve() not in (parent,*parent.parents),"请选择其他位置")
            parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            path=parent/name
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                raise Problem("同名文件夹已存在，请换一个名称或打开已有知识库")
            worker(engine, ["__workspace-init",str(path)])
        else:
            path=Path(a["path"]).resolve(strict=True)
            marker=path/".knowledge-workspace"
            require(marker.is_file() and marker.stat().st_size<=64 and marker.read_bytes()==b"hetero-knowledge-base/workspace-v1\n","目录中没有知识库，请在数据源页先建立索引")
        require((self.root/"mcp-server").resolve() not in path.parents,"不能添加主机身份目录")
        key=library_id(path)
        saved=local.get(key,{})
        label=name or saved.get("name") or ("默认知识库" if path.name=="knowledge" else path.name)
        require(len(label)<=40 and label.isprintable(),"名称最长 40 个字符")
        profile=self.root/"profiles"/(key+".json")
        profile.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        profile.write_bytes(encode(dict(version=1,workspace_id="desktop",scope_id="desktop",
            principal_id="local-user",whole_workspace=True,allow_excerpts=True,allow_memory=True,
            allow_write=False,data_dir=str(path),kb_path=str(self.runtime/("kb.exe" if os.name=="nt" else "kb")))))
        local[key]=dict(id=key,local=True,path=str(path),name=label,profile=str(profile),enabled=saved.get("enabled",False))
        save(self.path,self.data)
        return dict(id=key,name=label,path=str(path))

    def admin(self, action, args):
        opts = ["remote",action,"--state",str(self.root/"mcp-server/access")]
        if action == "share":
            item=self.local_list(True).get(args.get("library"))
            require(item,"只能共享本机已登记的知识库")
            sid=args["library"] if args["library"]!="local" else self.register(dict(action="register",path=item["path"]))["id"]
            policy=dict(sync=args.get("sync","on"),write=False)
            require(policy["sync"] in ("on","paused","off"))
            # Publish the policy before Rust makes the share visible to a
            # running exporter. Even the first poll must respect --sync off.
            if sid not in self.data.get("publication",{}):
                self.data.setdefault("publication",{})[sid]=policy
                save(self.path,self.data)
            opts += ["--data-dir",item["path"],"--name",item["name"],"--workspace-id",sid,
                     "--write","yes" if args.get("write") else "no"]
        if action == "unshare":
            opts += ["--workspace-id",args["workspace_id"]]
        if action == "revoke":
            opts += ["--device",args["device_id"]]
        engine=self.runtime/("kb.exe" if os.name=="nt" else "kb")
        result=json.loads(worker(engine,opts))
        if action in ("share","unshare"):
            policies=self.data.setdefault("publication",{})
            if action=="share":
                policies[result["workspace_id"]]=policy
            else:
                sid=args["workspace_id"]
                policies.pop(sid,None)
                for device in self.data.get("provide",{}).values():
                    try:
                        center_call(self.sources[device],"drop",dict(sid=sid))
                    except Exception:
                        result["pending"]=True
            save(self.path,self.data)
        if action=="join-code":
            state=service_state(self.root)
            if state:
                proof=dict(tag=binding(result["join_code"],state["server_id"]),expires=result["expires"])
                with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as tmp:
                    tmp.write(encode(proof))
                os.replace(tmp.name,self.root/"invite-binding.json")
                result["alias"]=state["alias"]
        if action=="devices":
            local=self.local_list(True)
            changed=False
            for share in result["workspaces"]:
                share["publication"]=self.data.get("publication",{}).get(share["workspace_id"],{})
                for lib in local.values():
                    if not share["available"]:
                        break
                    try:
                        same=Path(share["path"]).samefile(lib["path"])
                    except OSError:
                        continue
                    if same:
                        share["library"]=lib["id"]
                        if lib["name"]!=share["name"]:
                            worker(engine,["remote","rename-share","--state",str(self.root/"mcp-server/access"),
                                "--workspace-id",share["workspace_id"],"--name",lib["name"],"--data-dir",lib["path"]])
                            share["name"]=lib["name"]
                        break
                # A loopback enrollment may have cached a pre-rename display label.
                for source in self.sources.values():
                    if (source["host_id"]==result["host_id"] and source["workspace_id"]==share["workspace_id"]
                            and not source.get("personal") and source["name"]!=share["name"]):
                        source["name"]=share["name"]
                        changed=True
            if changed:
                save(self.path,self.data)
        return result

    def dispatch(self, a, trusted=False):
        op = a["action"]
        key = a.get("library")
        if op == "libraries" and trusted and self.agent:
            self.federation(manage=True)
        group = self.enabled() if op in ("libraries","search","evidence","original","private","contribute","dsh","answer_evidence") else {}
        marker=self.root/"knowledge-links-dsh.json"
        if op == "libraries":
            sources=[*self.local_list(trusted).values(),*self.sources.values(),*self.federation().values()]
            if self.agent and not trusted:
                sources=[s for s in sources if s["id"] in group]
            items=self.library_views(sources,trusted)
            for item in items:
                item["providing"]=item.get("id") in self.data.get("provide",{}).values()
                item["enabled"]=item["id"] in group
            if trusted:
                for item in items:
                    if item.get("local"):
                        item["share_id"]=library_id(Path(item["path"]).resolve())
                        item["paused"]=(self.root/"host-access-paused").exists()
            return dict(local="local" in group,local_available="local" in self.local_list(),libraries=items,dsh=marker.is_file())
        if op == "search":
            if trusted:
                a = dict(a, _desktop=True)
                if "libraries" in a:
                    require(set(a["libraries"]) == set(group), "检索范围已变化，请重新检索")
            else:
                require("_desktop" not in a and "focus_object" not in a)
            if key:
                require(key in group)
                group = {key:group[key]}
            require(group,"请先选择检索范围")
            if self.agent:
                a.setdefault("mode",self.prefs.get("mode","hybrid"))
                if not self.recall:
                    require(a.get("scope")!="memory","该宿主已关闭记忆检索")
                    a["scope"]="documents"
            return search(group,a,self.progress)
        if op == "original":
            require(key in group and group[key].get("federated"),"请选择已同步的联邦库")
            return center_call(group[key],"original",{k:a[k] for k in ("object_id","file_version","offset")})
        if op == "evidence":
            require(key in group,"请指定来源知识库")
            require(self.recall or not a["object_id"].startswith("memory:"),"该宿主已关闭记忆检索")
            return evidence(group[key],a)
        if op=="contribute":
            require(self.allow_notes and self.recall and a.get("target") in group)
            target=group[a["target"]]
            require(target.get("federated"),"请引用所选联邦库的原文")
            if not key:
                key=next((k for k,s in group.items() if s.get("personal") and s["host_id"]==target["host_id"]),None)
            require(key in group and group[key].get("host_id")==target["host_id"] and group[key].get("write"),
                    "请选本人的个人库或可写的共享库")
            require(group[key].get("personal") or a.get("shared") is True,"共享贡献需要明确指定目标库并确认")
            return center_call(group[key],"contribute",{k:a[k] for k in ("target","object_id","file_version","title","text","relation","request_id")})
        if op == "private":
            require(self.allow_notes,"该宿主已关闭个人记忆写入")
            if not key:
                own=[k for k,v in group.items() if v.get("personal")]
                key=own[0] if len(own)==1 and group[own[0]].get("center") else "local" if "local" in group else own[0] if len(own)==1 else None
            require(key=="local" or key in group and group[key].get("personal"),"只能向自己的个人知识库写入")
            require(key in group,"请选择个人记忆的保存位置")
            rid = "personal-"+str(uuid.UUID(a["request_id"]))
            return invoke(group[key],"apply_knowledge_change",dict(kind="memory.put",
                          record_id=rid,expected_revision=0,idempotency_key=rid,visibility="private",
                          memory_kind="handoff",title=a["title"],text=a["text"],evidence=[]))
        require(trusted,"只能由本人在客户端操作")
        if op=="center-management":
            src=self.sources[key]
            require(src.get("center") and not src.get("personal"))
            return center_call(src,"manage",a["request"])
        if op=="publication":
            require(a["sync"] in ("on","paused","off") and type(a["write"])==bool)
            require(key in {x["workspace_id"] for x in self.admin("devices",{})["workspaces"]})
            self.data.setdefault("publication",{})[key]=dict(sync=a["sync"],write=a["write"])
            save(self.path,self.data)
            return dict(ok=True)
        if op=="provide":
            src=self.sources[key]
            require(src.get("center") and not src["personal"])
            provide=self.data.setdefault("provide",{})
            if a["enabled"]:
                if provide.get(src["host_id"]) != key:
                    # A complete off/on cycle can happen between maintain() polls.
                    src["offer_session"] = uuid.uuid4().hex
                provide[src["host_id"]]=key
            else:
                center_call(self.sources[provide[src["host_id"]]],"withdraw")
                del provide[src["host_id"]]
            save(self.path,self.data)
            return dict(ok=True)
        if op == "answer_evidence":
            return answer_evidence(group, a["hits"])
        if op == "versions":
            return dict(versions=peer_versions(self.sources))
        if op=="dsh":
            if marker.exists():
                marker.unlink()
            else:
                require(group,"请先启用参与联合检索的库")
                self.root.mkdir(parents=True,exist_ok=True)
                marker.write_bytes(encode({"path":str(Path(sys.executable).resolve())}))
            return dict(enabled=marker.exists())
        if op in ("new","register"):
            return self.register(a)
        if op in ("devices","share","unshare","join-code","revoke"):
            return self.admin(op,a)
        if op in ("discover","enroll"):
            if op == "enroll":
                username = enrollment_name(a.get("username"), bool(a.get("proof")))
            if a.get("server_id"):
                from network import endpoint_id
                ident=re.sub(r"[ -]","",a["server_id"]).upper()
                a["code"]=re.sub(r"[ -]","",a["code"]).upper()
                try:
                    url=endpoint_id(ident,a.get("gateway"))
                except (OSError,ValueError,EOFError):
                    raise Problem("未找到在线服务器，请核对 ID 和网关")
                info=fetch(url,"/v1/info","")
                if len(ident)==12:
                    proof=info.get("invitation",{})
                    require(proof.get("expires")==-1 or proof.get("expires",0)>time.time(),"加入码已过期，请重新获取")
                    require(bool(re.fullmatch("[A-Z2-9]{16}",a["code"])) and hmac.compare_digest(
                        proof.get("tag",""),binding(a["code"],url.rsplit("/",1)[1])),"请核对服务器 ID 和加入码")
                peer = compatibility(info)
                require(peer["state"] != "incompatible",
                        f"远端 {peer['version'] or '未知版本'} 使用协议 {peer.get('api')}，本机协议 1 不兼容，请更新较旧的一端")
                host=info["host_id"]
                a["server_id"]=ident
            else:
                url,host=a["url"].rstrip("/"),a["host_id"]
            listing=fetch(url,"/v1/workspaces",a["code"],host=host)
            require(listing["host_id"]==host)
            if op=="discover":
                return listing
            ids=a.get("ids") or [a.get("workspace_id")]
            names={i["workspace_id"]:i["name"] for i in listing["workspaces"]}
            require(all(i in names for i in ids) and len(set(ids))==len(ids),"请选择要加入的知识库")
            require(not any(x["host_id"]==host and x["username"]!=username for x in self.sources.values()),
                    "此设备已使用其他身份连接这台服务器，请先断开原身份")
            body=dict(username=username,workspace_id=ids[0],additional=ids[1:])
            if a.get("proof"):
                body["transfer_code" if a["proof"].startswith("pair-") else "recovery_key"]=a["proof"][5:] if a["proof"].startswith("pair-") else a["proof"]
            result=fetch(url,"/v1/enroll",a["code"],body,host)
            require(result["host_id"]==host)
            before=[self.scope_key(i) for i in [*self.sources.values(),*self.local_list().values()] if self.authorized(i)]
            for grant in result["libraries"]:
                key=grant["device_id"]
                space=grant["workspace_id"]
                for prev,old in list(self.sources.items()):
                    if old["host_id"]==host and old["workspace_id"]==space:
                        if self.data.get("provide",{}).get(host)==prev:
                            self.data["provide"][host]=key
                        for prefs in self.data.get("agents",{}).values():
                            if "ids" in prefs:
                                prefs["ids"]=[key if item==prev else item for item in prefs["ids"]]
                            if prev in prefs.get("children",{}):
                                prefs["children"][key]=prefs["children"].pop(prev)
                        for filters in self.data.get("filters",{}).values():
                            filters["excluded"]=[key if item==prev else item for item in filters.get("excluded",[])]
                        del self.sources[prev]
                name=(result["username"]+" 的个人知识库") if grant["personal"] else names[space]
                self.sources[key]=dict(grant,id=key,url=url,name=name,enabled=not self.agent,agent_only=self.agent,host_id=host,
                                        username=result["username"],server_id=a.get("server_id",""),center=listing.get("federation")==1)
            if listing.get("federation")==1 and a.get("provide") and not self.agent:
                self.data.setdefault("provide",{})[host]=result["device_id"]
            self.children=None
            if self.agent:
                self.grants["ids"]=list(dict.fromkeys(self.grants.get("ids",before)+[g["device_id"] for g in result["libraries"]]))
                self.data.setdefault("agents",{})[self.agent]=self.grants
            save(self.path,self.data)
            return dict(id=result["device_id"],recovery_key=result["recovery_key"],count=len(result["libraries"]))
        if op=="toggle" and key in self.federation():
            hidden=set(self.data.get("hidden_federated",[]))
            (hidden.discard if a["enabled"] else hidden.add)(key)
            self.data["hidden_federated"]=list(hidden)
            included=set(self.data.get("selected_federated",[]))
            (included.add if a["enabled"] else included.discard)(key)
            self.data["selected_federated"]=list(included)
            self.federation()[key]["enabled"]=a["enabled"]
        elif op=="toggle" and key in self.data.get("locals",{}):
            self.data["locals"][key]["enabled"]=bool(a["enabled"])
            self.data.setdefault("choices",{})[key]=bool(a["enabled"])
        elif op=="toggle" and key=="local":
            current=self.local_list().get("local")
            require(current,"本机知识库暂不可用")
            ident=library_id(current["path"])
            self.data.setdefault("choices",{})[ident]=bool(a["enabled"])
            if ident in self.data.get("locals",{}):
                self.data["locals"][ident]["enabled"]=bool(a["enabled"])
            self.data["local"]=bool(a["enabled"])
        else:
            require(key in self.sources)
            src=self.sources[key]
            if op=="proposal":
                return proposal(src,a)
            if op=="publish":
                return publish(src,a)
            if op=="transfer":
                code=fetch(src["url"],"/v1/transfer",src["token"],{},src["host_id"])
                return dict(code="pair-"+code["transfer_code"])
            if op=="toggle":
                src["enabled"]=bool(a["enabled"])
            elif op=="forget":
                device=self.data.get("provide",{}).get(src["host_id"])
                if device:
                    center_call(self.sources[device],"withdraw")
                    del self.data["provide"][src["host_id"]]
                for ident,old in list(self.sources.items()):
                    if old["host_id"]==src["host_id"] and old["username"]==src["username"]:
                        del self.sources[ident]
            else:
                raise Problem("未知操作")
        save(self.path,self.data)
        return dict(ok=True)
