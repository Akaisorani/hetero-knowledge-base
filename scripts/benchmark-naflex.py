"""Windows fixed-vs-NaFlex visual holdout, including process-tree resource counters."""
import argparse
import ctypes
from ctypes import wintypes as win
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw
from skimage import data


class BasicAccounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int64) for name in ("user", "kernel", "period_user", "period_kernel")] + [
        (name, win.DWORD) for name in ("faults", "total", "active", "terminated")]


class BasicLimit(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", win.DWORD),
                ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", win.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD)]


class ExtendedLimit(ctypes.Structure):
    _fields_ = [("basic", BasicLimit), ("io", ctypes.c_uint64 * 6), ("process_limit", ctypes.c_size_t),
                ("job_limit", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


class Job:
    def __init__(self):
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, win.LPCWSTR], win.HANDLE),
            "AssignProcessToJobObject": ([win.HANDLE, win.HANDLE], win.BOOL),
            "QueryInformationJobObject": ([win.HANDLE, ctypes.c_int, ctypes.c_void_p, win.DWORD, ctypes.c_void_p], win.BOOL),
            "CloseHandle": ([win.HANDLE], win.BOOL),
        }
        for name, (inputs, output) in signatures.items():
            function = getattr(library, name)
            function.argtypes, function.restype = inputs, output
        self.api = library
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def query(self, kind, layout):
        result = layout()
        if not self.api.QueryInformationJobObject(self.handle, kind, ctypes.byref(result), ctypes.sizeof(result), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def run(self, argv, environment):
        start = time.perf_counter()
        try:
            with subprocess.Popen(argv, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                if not self.api.AssignProcessToJobObject(self.handle, int(process._handle)):
                    process.kill()
                    raise ctypes.WinError(ctypes.get_last_error())
                stdout, stderr = process.communicate(timeout=240)
                assert process.returncode == 0, stderr.decode(errors="replace")
            elapsed = time.perf_counter() - start
            accounting = self.query(1, BasicAccounting)
            memory = self.query(9, ExtendedLimit)
            return json.loads(stdout), {
                "wall_s": round(elapsed, 4),
                "cpu_s": round((accounting.user + accounting.kernel) / 1e7, 4),
                "peak_mib": round(memory.peak_job / 2**20, 2),
                "processes": accounting.total,
            }
        finally:
            self.api.CloseHandle(self.handle)


SCREENS = {
    "logs": "超宽深色运维界面，左侧密集彩色日志，右侧有绿色实时负载曲线",
    "diff": "超宽代码差异比较界面，左右并排的红色删除和绿色新增代码块",
    "kanban": "超宽项目看板，横向多列各放着大小不一的任务卡片",
    "timeline": "超宽音频编辑工作站，多行不同颜色的声音波形轨道和竖直播放头",
    "workflow": "超宽流程编排画布，上面有方框节点和分叉连线",
    "dashboard": "超宽监控仪表盘，同时有饼图、递增柱状图和温度曲线",
}
BOXES = {
    "horizontal": "横着排列的蓝色箱线图，长方形盒子和须都水平延伸",
    "outliers": "竖向品红色箱线图，每组箱子外有明显离群小点",
    "paired": "红蓝两组并列箱线图，每个类别都有两个相邻的窄箱和误差须",
    "fanned": "橙色箱线图，从左到右的箱子由紧凑逐渐变宽变高",
}
CHARTS = {
    "roc": "带灰色斜虚线基线的 ROC 曲线，多条折线向左上角弯",
    "gantt": "多种颜色的横条在时间轴上不同位置开始结束的甘特图",
    "qq": "正态 QQ 图，紫色散点大多沿斜对角线排列",
    "radar": "多组叠起来的蜘蛛网雷达图，多边形分布在放射轴上",
    "waterfall": "正负柱子悬空组成阶梯的瀑布图",
    "contour": "彩色地形等高线图，由多层嵌套的封闭曲线组成",
}


def screenshot(kind):
    image = Image.new("RGB", (4400, 900), "#e4ebf2")
    draw = ImageDraw.Draw(image)
    random = np.random.default_rng(8842)
    dark = kind in ("logs", "timeline", "diff")
    bg = "#161d28" if dark else "#fbfcfe"
    draw.rectangle((24, 24, 4376, 874), fill=bg)
    draw.rectangle((24, 24, 4376, 112), fill="#374457" if dark else "#d9e5f1")
    for index in range(15):
        x = 77 + 107 * index
        draw.rounded_rectangle((x, 54, x+61, 79), 8, fill="#7b8b9e")
    if kind in ("logs", "diff"):
        for pane in range(2):
            start = 80+2200*pane
            if kind == "logs" and pane == 1:
                vertices = [(start+i*11, 680-int(100*math.sin(i*.07))-int(random.integers(0, 97))) for i in range(174)]
                draw.line(vertices, fill="#5add87", width=12)
                continue
            for index, y in enumerate(range(151, 850, 37)):
                if kind == "diff" and index in (3,4,5,11,12):
                    draw.rectangle((start,y-8,start+2000,y+19),fill="#6a3539" if pane==0 else "#2c6746")
                x = start + (index%4)*85
                for word in range(13):
                    width = int(random.integers(20, 108))
                    draw.rectangle((x,y,x+width,y+10),fill=("#d599e2","#57ce8e","#f9c278","#8ebbe5")[word%4])
                    x += width + 20
    elif kind == "kanban":
        for col in range(7):
            x = 67+col*619
            draw.rounded_rectangle((x,153,x+582,848),23,fill="#eef3fa")
            draw.rectangle((x+25,180,x+250,200),fill="#788da8")
            for index in range(3+int(col%2)):
                y = 241+index*139
                draw.rounded_rectangle((x+22,y,x+554,y+114),24,fill="#ffffff",outline="#b5c6d8",width=4)
                draw.rectangle((x+52,y+28,x+138,y+46),fill=("#df9b53","#65b194","#7296d1")[(col+index)%3])
    elif kind == "timeline":
        for track in range(5):
            y = 150+track*137
            draw.rounded_rectangle((295,y,4240,y+117),20,fill=("#59769e","#825887","#39705b","#806e49","#527177")[track])
            middle = y+62
            for i in range(342):
                x=330+i*11
                amplitude=int(abs(math.sin(i*.109+track))*random.integers(4,52))
                draw.line((x,middle-amplitude,x,middle+amplitude),fill="#cedfe9",width=4)
        draw.line((3130,120,3130,849), fill="#ffcf63", width=10)
    elif kind == "workflow":
        xs=[420,1500,2670,3900]
        ys=[(452,), (278,645), (239,475,710), (475,)]
        for index, x in enumerate(xs[:-1]):
            for node in ys[index]:
                for following in ys[index+1]:
                    draw.line((x+125,node,x+450,node,x+450,following,xs[index+1]-125,following),fill="#7d90a5",width=9)
        for index,x in enumerate(xs):
            for y in ys[index]:
                draw.rounded_rectangle((x-125,y-64,x+125,y+64),23,fill=("#548cc2","#81be91","#e8b36a","#9281be")[index])
    else:
        for pane in range(3):
            start=93+1420*pane
            draw.rounded_rectangle((start,142,start+1350,847),28,fill="#edf1f6")
        bounds=(440,248,902,711)
        for lo,hi,color in [(0,110,"#8bb4dd"),(110,282,"#55987c"),(282,360,"#ebad5e")]:
            draw.pieslice(bounds,lo,hi,fill=color)
        for index in range(12):
            x=1605+index*81
            draw.rectangle((x,735-(index+1)*43,x+58,735),fill="#728bc6")
        draw.line([(3020+i*9,560-int(150*math.sin(i*.07)-80*math.sin(i*.16))) for i in range(130)],
                  fill="#a65d5f",width=15)
    return image


def chart(kind):
    random = np.random.default_rng(4229)
    fig = plt.figure(figsize=(12.7, 6.2), dpi=200)
    ax = fig.add_subplot(111, projection="polar" if kind == "radar" else None)
    if kind in BOXES:
        pulse = [random.normal(3+i/4,.22+i*.21,140) for i in range(7)]
        if kind == "horizontal":
            ax.boxplot(pulse[:5],orientation="horizontal",patch_artist=True,boxprops={"facecolor":"#518ab6"})
        elif kind == "outliers":
            pulse = [list(v)+[8+i*.1,8.3,-1] for i,v in enumerate(pulse)]
            ax.boxplot(pulse,patch_artist=True,boxprops={"facecolor":"#b92483"})
        elif kind == "paired":
            for diff,color in [(-.17,"#d04549"),(.17,"#3976b0")]:
                ax.boxplot([v+diff for v in pulse[:5]],positions=np.arange(1,6)+diff,widths=.25,
                           patch_artist=True,boxprops={"facecolor":color})
        else:
            ax.boxplot(pulse,widths=np.linspace(.20,.78,len(pulse)),patch_artist=True,
                       boxprops={"facecolor":"#f09d3e"})
    elif kind == "roc":
        x=np.linspace(0,1,17)
        ax.plot(x,x,"--",color="#a3a4a5")
        for exponent in (.40,.56,.68):
            ax.plot(x,x**exponent,drawstyle="steps-post",linewidth=2)
    elif kind == "gantt":
        for index in range(11):
            ax.barh(index,random.uniform(2,7),left=index*.8+random.uniform(0,2))
    elif kind == "qq":
        x=np.sort(random.normal(size=190))
        y=x+random.normal(scale=.06,size=x.size)+x**3*.035
        ax.plot([x.min(),x.max()],[x.min(),x.max()],color="#858585")
        ax.scatter(x,y,s=15,color="#8b448b")
    elif kind == "radar":
        angles=np.linspace(0,2*np.pi,9)
        for color in ("#936aba","#57a896","#dc9557"):
            v=np.r_[random.uniform(.3,1,8),0]
            v[-1]=v[0]
            ax.plot(angles,v,color=color)
            ax.fill(angles,v,color=color,alpha=.17)
    elif kind == "waterfall":
        increments=np.asarray([2,4,-1,3,-3,2,-2,4,-1])
        levels=np.r_[0,np.cumsum(increments[:-1])]
        ax.bar(range(len(levels)),increments,bottom=levels,color=["#549984" if v>0 else "#c26b56" for v in increments])
    else:
        x,y=np.meshgrid(np.linspace(-3,3,150),np.linspace(-2,2,100))
        z=np.exp(-(x**2+y**2)/3)+.26*np.exp(-((x-1.4)**2+(y+1)**2))
        ax.contourf(x,y,z,levels=13,cmap="plasma")
        ax.contour(x,y,z,levels=13,colors="#ddd3ee",linewidths=.3)
    ax.set_xticklabels([])
    ax.set_yticklabels([])
    fig.tight_layout(pad=1)
    fig.canvas.draw()
    image=Image.fromarray(np.asarray(fig.canvas.buffer_rgba())[:,:,:3].copy())
    plt.close(fig)
    return image


def prepare(source):
    cases=[]
    for group, prompts, render in (("wide",SCREENS,screenshot),("box",BOXES,chart),("chart",CHARTS,chart)):
        for key,query in prompts.items():
            file=f"{9019 + 147*len(cases)}.jpg"
            render(key).save(source/file,quality=92,subsampling=0)
            cases.append({"type":group,"label":key,"query":query,"file":file})
    for index, name in enumerate(("brick","grass","gravel","moon","page","colorwheel")):
        Image.fromarray(getattr(data,name)()).convert("RGB").save(source/f"{4973+131*index}.jpg",quality=92)
    return cases


def main():
    parser=argparse.ArgumentParser()
    for name in ("--kb","--ffmpeg","--output"):
        parser.add_argument(name,type=Path,required=True)
    profiles=("fixed","naflex-int8")
    for name in profiles:
        parser.add_argument("--"+name,type=Path)
    parser.add_argument("--profiles",nargs="+",choices=profiles,default=["fixed","naflex-int8"])
    args=parser.parse_args()
    models={"fixed":args.fixed,"naflex-int8":args.naflex_int8}
    for name in args.profiles:
        if models[name] is None:
            parser.error(f"--{name} is required for the {name} profile")
    ffmpeg=args.ffmpeg.resolve()
    environment={**os.environ,"KB_FFMPEG_PATH":str(ffmpeg),"KB_FFPROBE_PATH":str(ffmpeg.with_name("ffprobe.exe"))}
    environment.pop("KB_OCR_TESSERACT",None)

    def run(*flags):
        return Job().run([str(args.kb.resolve()),*map(str,flags)],environment)

    with tempfile.TemporaryDirectory(prefix="kb-naflex-holdout-") as tmp:
        root=Path(tmp)
        source,workspace=root/"images",root/"workspace"
        source.mkdir()
        cases=prepare(source)
        run("ingest","--root",source,"--data-dir",workspace,"--extensions","jpg","--embedding","test")
        output={}
        for name in args.profiles:
            path=models[name].resolve()
            size=sum(file.stat().st_size for file in path.rglob("*") if file.is_file()
                     and (file.suffix in (".onnx",".onnx_data") or file.name=="tokenizer.json"))
            options=("--data-dir",workspace,"--model-dir",path,"--profile",name)
            report,index=run("vision-index",*options)
            assert report["failed"]==0,report
            store=workspace/{"fixed":"siglip2-vision-v1.sqlite3","naflex-int8":"siglip2-naflex-int8-p576.sqlite3"}[name]
            rows=[]
            for case in cases:
                result,timing=run("vision-search",*options,"--query",case["query"],"--top-k",10)
                names=[Path(hit["source"]["path"]).name for hit in result["evidence"]]
                rank=names.index(case["file"])+1 if case["file"] in names else None
                rows.append({**case,"rank":rank,"top3_files":names[:3],"resources":timing})
            recalls={}
            for kind in ("wide","box","chart","all"):
                selected=[row["rank"] for row in rows if kind=="all" or row["type"]==kind]
                recalls[kind]={"n":len(selected),"top1":sum(rank==1 for rank in selected),
                               "top3":sum(rank is not None and rank<=3 for rank in selected),
                               "mrr10":round(statistics.mean((1/rank) if rank else 0 for rank in selected),3)}
            query={metric:round(statistics.median(row["resources"][metric] for row in rows),4)
                   for metric in ("wall_s","cpu_s","peak_mib")}
            query["worst_peak_mib"]=max(row["resources"]["peak_mib"] for row in rows)
            metrics={"recall":recalls,"index":index,"query":query,"vectors":report["indexed"],
                     "index_bytes":store.stat().st_size,"asset_bytes":size}
            output[name]={**metrics,"cases":rows}
            print(json.dumps({name:metrics}),flush=True)
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    main()
