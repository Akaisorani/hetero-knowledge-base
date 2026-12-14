"""Fixed OCR-free visual holdout and preprocessing ablation on Windows or Linux."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from skimage import data


PHOTOS = {
    "astronaut": "穿宇航服的人",
    "chelsea": "近距离拍摄的一只虎斑猫",
    "coffee": "深色杯子里的咖啡",
    "rocket": "一枚高耸的火箭立在发射台",
    "coins": "摊开排列的多枚硬币",
    "hubble_deep_field": "黑色夜空里的许多遥远星系",
}

CHARTS = {
    "spectrum": "快速振荡的波形和逐渐变窄的包络",
    "heatmap": "对角线颜色更亮的混淆矩阵热力图",
    "scatter": "由分成三簇的彩色点组成的散点图",
    "log_curve": "两条曲线先快速下降随后趋于平坦的损失曲线",
    "boxplot": "分组箱线图，有中位数线和上下须",
}

SCREENS = {
    "terminal": "黑色终端上显示多行命令输出和光标",
    "ide": "左边文件树右边是多色代码的桌面编辑器",
    "chat": "即时消息软件中左右交替排列的聊天气泡",
    "files": "文件管理器以网格展示许多黄色文件夹图标",
    "settings": "系统设置窗口中排成一列的开关与滑块",
}


def chart(kind):
    rng = np.random.default_rng(4026)
    fig, ax = plt.subplots(figsize=(13, 7), dpi=190)
    x = np.linspace(0, 10, 500)
    if kind == "spectrum":
        envelope = np.exp(-x / 5)
        ax.plot(x, envelope * np.sin(16*x), color="#293c90", lw=1)
        ax.plot(x, envelope, "--", color="#ca7040")
        ax.plot(x, -envelope, "--", color="#ca7040")
    elif kind == "heatmap":
        a = rng.uniform(0, 0.2, (9, 9)) + np.diag(np.linspace(0.6, 1, 9))
        fig.colorbar(ax.imshow(a, cmap="viridis"), ax=ax)
    elif kind == "scatter":
        for index, (x0, y0, color) in enumerate([(1, 3, "#233dab"), (3, 1, "#e3621a"), (4, 4, "#2c935c")]):
            xy = rng.normal((x0, y0), 0.24, size=(130, 2))
            ax.scatter(xy[:, 0], xy[:, 1], color=color, s=12, marker=["o", "^", "s"][index])
    elif kind == "log_curve":
        ax.plot(x, np.exp(-x / 1.2) + 0.054, color="#b7193d", lw=3)
        ax.plot(x, 0.8*np.exp(-x / 1.6) + 0.039, color="#237583", lw=3)
        ax.set_yscale("log")
    else:
        datasets = [rng.normal(5+offset/2, 1+offset/10, size=120) for offset in range(7)]
        ax.boxplot(datasets, patch_artist=True, boxprops={"facecolor": "#b7e3ee"})
    ax.set_xticklabels([])
    ax.set_yticklabels([])
    fig.tight_layout(pad=2)
    fig.canvas.draw()
    image = Image.fromarray(np.asarray(fig.canvas.buffer_rgba())[:, :, :3].copy())
    plt.close(fig)
    return image


def screen(kind):
    rng = np.random.default_rng(915)
    image = Image.new("RGB", (2500, 1350), "#aab2bd")
    art = ImageDraw.Draw(image)
    dark = kind in ("terminal", "ide")
    background = "#181c28" if dark else "#fafafd"
    art.rounded_rectangle((105, 90, 2390, 1250), radius=32, fill=background)
    art.rounded_rectangle((105, 90, 2390, 177), radius=25, fill="#343949" if dark else "#dce4ed")
    for i, color in enumerate(("#ef756a", "#ffc84c", "#57ce8a")):
        art.ellipse((150+i*56, 118, 178+i*56, 146), fill=color)
    if kind in ("ide", "files", "chat", "settings"):
        art.rectangle((107, 175, 575, 1220), fill="#22293a" if dark else "#e7eef6")
        for y in range(210, 1100, 73):
            art.rectangle((139, y, 167, y+25), fill="#7094bd")
            art.rounded_rectangle((193, y+1, int(rng.integers(280, 470)), y+17), 7, fill="#8ca0b6")
    if kind in ("terminal", "ide"):
        for line, y in enumerate(range(218, 1190, 33)):
            x = 642 + 37*(line % 5) if kind == "ide" else 150
            for col in range(11 if kind == "ide" else 15):
                width = int(rng.integers(10, 70))
                if kind == "ide":
                    color = ("#caa2e3", "#4ec996", "#85c0e8", "#d99762")[col % 4]
                else:
                    color = "#d6f4df" if col % 4 else "#49cb6c"
                art.rounded_rectangle((x, y, x+width, y+8), 2, fill=color)
                x += width+13
        if kind == "terminal":
            art.rectangle((154, 1180, 178, 1197), fill="#77f6a0")
    elif kind == "chat":
        for i, y in enumerate(range(250, 1040, 145)):
            x = 670 if i % 2 else 1530
            color = "#e8eefa" if i % 2 else "#d7f2d5"
            art.ellipse((x, y+13, x+63, y+76), fill="#829aaf")
            art.rounded_rectangle((x+89, y, x+640, y+100), 25, fill=color)
            art.rounded_rectangle((x+129, y+28, x+500, y+44), 8, fill="#8c9dab")
    elif kind == "files":
        for row in range(5):
            for col in range(7):
                x, y = 705+col*230, 242+row*188
                art.rounded_rectangle((x,y,x+65,y+33),9,fill="#d4a733")
                art.rounded_rectangle((x,y+23,x+135,y+109),13,fill="#f7cd5d")
    else:
        for i, y in enumerate(range(246, 1160, 141)):
            art.rounded_rectangle((695,y,2215,y+106),18,fill="#eef1f6")
            art.rounded_rectangle((737,y+33,1090,y+54),8,fill="#8596aa")
            if i % 2:
                art.rounded_rectangle((1970,y+31,2125,y+76),24,fill="#4782d1")
                art.ellipse((2076,y+33,2118,y+75),fill="#fafafa")
            else:
                art.line((1750,y+52,2120,y+52),fill="#5c99de",width=9)
                art.ellipse((1934,y+36,1966,y+68),fill="#325b84")
    return image


def main():
    parser=argparse.ArgumentParser()
    for argument in ("--kb","--model-dir","--ffmpeg","--output"):
        parser.add_argument(argument, required=True, type=Path)
    parser.add_argument("--variant",action="append",choices=["whole_stretch","whole_fit","whole_and_tiles","fit_and_tiles"])
    parser.add_argument("--fit-kb",type=Path,help="experimental CLI with fit-and-pad preprocessing on the whole view")
    args=parser.parse_args()
    ffmpeg=args.ffmpeg.resolve()
    model=args.model_dir.resolve()
    environment=os.environ.copy()
    environment.pop("KB_OCR_TESSERACT",None)
    environment.update(KB_FFMPEG_PATH=str(ffmpeg),KB_FFPROBE_PATH=str(ffmpeg.with_name("ffprobe"+ffmpeg.suffix)))

    def run(*argv, executable):
        process=subprocess.run([str(executable.resolve()),*map(str,argv)],env=environment,
                               encoding="utf-8",capture_output=True,timeout=180)
        assert process.returncode==0, process.stderr
        return json.loads(process.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-vision-holdout-") as test_dir:
        root=Path(test_dir)
        variants=args.variant or (["whole_stretch","whole_fit","whole_and_tiles"] + (["fit_and_tiles"] if args.fit_kb else []))
        if "fit_and_tiles" in variants:
            assert args.fit_kb, "fit_and_tiles comparison requires --fit-kb"
        for variant in variants:
            (root / variant).mkdir()
        cases=[]
        photos=dict(PHOTOS, camera=None, horse=None, immunohistochemistry=None, retina=None)
        groups=[("photo",photos,lambda key:Image.fromarray(getattr(data,key)()).convert("RGB")),
                ("chart",CHARTS,chart),("screen",SCREENS,screen)]
        for group, prompts, render in groups:
            for key, query in prompts.items():
                name=f"{1207+87*len(list((root / variants[0]).iterdir()))}.png"
                if query:
                    cases.append({"group":group,"key":key,"query":query,"expected":name})
                img=render(key)
                for variant in variants:
                    if variant=="whole_stretch":
                        result=img.resize((224,224),Image.Resampling.BICUBIC)
                    elif variant=="whole_fit":
                        result=ImageOps.pad(img,(224,224),method=Image.Resampling.BICUBIC,color="#808080")
                    else:
                        result=img
                    result.save(root / variant / name)

        result={}
        for variant in variants:
            workspace=root / (variant+"_kb")
            executable=args.fit_kb if variant=="fit_and_tiles" else args.kb
            run("ingest","--data-dir",workspace,"--root",root / variant,"--extensions","png","--embedding","test",executable=executable)
            report=run("vision-index","--data-dir",workspace,"--model-dir",model,executable=executable)
            assert report["failed"]==0, report
            ranks=[]
            for case in cases:
                evidence=run("vision-search","--data-dir",workspace,"--model-dir",model,"--query",case["query"],"--top-k","10",executable=executable)["evidence"]
                names=[Path(hit["source"]["path"]).name for hit in evidence]
                rank=names.index(case["expected"])+1 if case["expected"] in names else None
                ranks.append({**case,"rank":rank,"top1":names[0] if names else None})
            metrics={name: {
                "n":len(group),
                "r1":sum(row["rank"]==1 for row in group),
                "r3":sum(row["rank"] is not None and row["rank"]<=3 for row in group),
                "mrr10":round(sum((1/row["rank"]) if row["rank"] else 0 for row in group)/len(group),3),
            } for name,group in [(g,[row for row in ranks if row["group"]==g]) for g,_,_ in groups]+[("all",ranks)]}
            result[variant]={"metrics":metrics,"indexed_regions":report["indexed"],"cases":ranks}
            print(json.dumps({variant:metrics}),flush=True)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf-8")


if __name__=="__main__":
    main()
