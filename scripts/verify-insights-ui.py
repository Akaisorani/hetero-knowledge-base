"""Exercise the desktop insight pane in Edge, bridging to the real CLI and campaign fixture.
Requires playwright, KB_ENGINE_MANIFEST and KB_TEST_POSTGRES_DSN. Uses a fresh synthetic library.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright

ui = Path("apps/desktop/ui")
binary = Path(sys.argv[1]).resolve()
manifest = os.environ["KB_ENGINE_MANIFEST"]
scans = []
checks = []


def call(action, *args):
    out = subprocess.check_output([binary, action, "--data-dir", str(workspace), *args], timeout=75)
    return json.loads(out)


def bridge(r):
    action = r["action"]
    if action == "catalog":
        return call(action)
    if action == "insights":
        args = [x for k in ("table", "dimension", "period", "metric", "label") for x in ("--"+k, r[k])]
        summary = call(action, "--managed", "yes", *args)
        checks.append(summary["changed"])
        return summary
    if action == "sql":
        return call(action, "--mode","analyzed", "--query", r["sql"], "--params", json.dumps(r["params"]))
    if action == "evidence":
        return call(action, "--object-id", r["object_id"], "--file-version", str(r["file_version"]))
    if action == "index":
        scans.append(call("ingest", "--root", r["root"], "--extensions", "md", "--embedding", "test")["scan"])
        return call("sources")["sources"]
    raise ValueError(action)


with tempfile.TemporaryDirectory() as temp, sync_playwright() as p:
    workspace = Path(temp)/"index"
    browser = p.chromium.launch(channel=os.environ.get("TEST_BROWSER","msedge"))
    page = browser.new_page(viewport={"width": 1024, "height": 740})
    page.on("pageerror", lambda error: print("Page error:", error))
    # Only serve the module under test. No access to arbitrary local files.
    html = (ui/"index.html").read_text(encoding="utf8")
    page.route("http://localhost/**", lambda route: route.fulfill(
        body=html.split("<body",1)[-1].split("<script",1)[0], content_type="text/html")
        if route.request.url.endswith("/") else route.fulfill(
            path=ui/route.request.url.split("/")[-1], content_type="text/javascript")
        if route.request.url.split("/")[-1] in {"english.js","language.js","insights.js"} else route.abort())
    page.expose_function("bridge", bridge)
    page.goto("http://localhost/")
    page.evaluate("""async ([workspace,manifest])=>{
      const {bindInsights,routeMetric}=await import('/insights.js');
      const $=id=>document.getElementById(id);
      const app=window.app={sources:[],settings:{workspace,agentMaintain:true}};
      const task=(_,fn)=>window.done=fn();
      window.routeMetric=routeMetric;
      window.pane=bindInsights({$,app,perform:bridge,pathKey:s=>s.replaceAll('\\\\','/').toLowerCase(),
        databaseSources:()=>[{enabled:true,path:manifest}],storage:'test',scanTask:task,readTask:task,
        indexSource:async root=>app.sources=await bridge({action:'index',root}),notify:()=>{},
        previewEvidence:(w,id,v)=>window.preview=[id,v]});
      $('insight-load').click();
      await window.done;
      const table=$('insight-table');
      table.selectedIndex=[...table.options].findIndex(o=>o.text==='remote.sales');
      table.onchange();
      $('insight-label').value='销售额（分）';
      $('insight-form').requestSubmit();
      await window.done;
    }""", [str(workspace),manifest])
    assert scans[0]["added"] == 31
    assert page.evaluate("""async ()=>{
        app.settings.insights[0].checked=0;
        pane.tick();
        await window.done;
        return !!app.settings.insights[0].checked;
    }""")
    assert checks == [True,False] and len(scans) == 1
    for q in ["12月哪个地区销售额最高？","Which region has the highest amount in month 12?"]:
        assert page.evaluate("""async q=>{
          if(!pane.tryRoute(q))return false;
          await window.done;
          const p=document.querySelector('#analytic-result');
          p.querySelector('button')?.click();
          return p.innerText.includes('212880000') && !!window.preview;
        }""",q), page.locator("#analytic-result").text_content()
    assert page.evaluate("""async ()=>{
      window.preview=null;
      if(!pane.tryRoute("第12期哪个地区销售额环比增长额最大？"))return false;
      await window.done;
      const p=document.querySelector('#analytic-result');
      p.querySelector('button')?.click();
      return p.innerText.includes('202211456') && p.innerText.includes('10668544') && !!window.preview;
    }"""), page.locator("#analytic-result").text_content()
    for period, region in [(2,27),(4,27),(6,27),(8,12),(10,4),(12,7)]:
        assert page.evaluate("""async ([period,region])=>{
          window.preview=null;
          if(!pane.tryRoute("第 "+period+" 期销售总额最高的是哪个地区？"))return false;
          await window.done;
          const p=document.querySelector('#analytic-result');
          p.querySelector('button')?.click();
          return p.innerText.includes("region_id = "+region+" ·") && !!window.preview;
        }""",[period,region]),period
    for q in ["12月北京销售额最高？","第2期销售额增长最多","12月销售额最低的原因","1月和2月销售额最高？","最低销售额","12月利润最高？"]:
        assert not page.evaluate("q=>pane.tryRoute(q)",q),q
    path = Path(page.evaluate("app.settings.insights[0].directory"))/"region_id-7.md"
    path.write_text("changed after indexing", encoding="utf8")
    assert page.evaluate("""async ()=>{
        pane.tryRoute("第12期哪个地区销售额最高？");
        await window.done;
        const p=document.querySelector('#analytic-result');
        return !p.querySelector("button") && p.innerText.includes("未核对");
    }""")
    print("PASS", checks, len(scans), "8 rankings, 1 period change, 6 abstentions, stale proof withheld")
    browser.close()
