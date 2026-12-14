# SigLIP 2 NaFlex 留出验证

## 对照方案

- **当前默认**。SigLIP 2 Base/224 INT8。整图缩放到 224 × 224，长边超过 2048 像素的图片也索引重叠分块。按文件合并结果。[固定模型版本](https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/tree/ba1f3b0843f24bc5417d38e19c37b287d719b2f4)
- **NaFlex 试验**。SigLIP 2 Base/16 NaFlex INT8，按原始宽高比分配最多 576 个 16 × 16 图像块，每张图只取一份固定维数的向量。每个视频代表帧沿用同样的图像处理。文字和图像使用同一导出版本的编码器，权重和 tokenizer 固定 SHA-256 与文件大小。[Google 模型](https://huggingface.co/google/siglip2-base-patch16-naflex) · [固定量化权重](https://huggingface.co/coalaura/siglip2-base-patch16-naflex-ONNX/tree/2e7cf45ce66dc35949ca44d61207826641ed5827) · [模型预处理](https://github.com/huggingface/transformers/blob/v4.56.2/src/transformers/models/siglip2/image_processing_siglip2.py)

## 样本与计量

共 22 张图片。16 张目标图为 6 张 4400 × 900 合成截图、4 张箱线图和 6 张其他专业图表。额外加入 6 张干扰图。每条中文描述对应一张目标图，文件名使用数字，关闭 OCR。两组使用同一来源、同一文件版本、相同的查询和返回深度，按文件去重。资源测试使用 AMD Ryzen 7 8845H、Windows x64 和隔离目录中的 ONNX Runtime 1.31.0 CPU。索引计时从视觉建索引命令启动到退出。每条查询启动新 CLI 进程，因此查询计时含校验权重与初始化模型的成本。峰值内存采用 Windows Job Object 的进程树提交内存，CPU 为进程树的用户态与内核态时间总和。索引体积只计新增的视觉 SQLite 文件。

## 结果

| 留出分组 | Base/224 Top-1 | NaFlex Top-1 | Base/224 Top-3 | NaFlex Top-3 |
| --- | ---: | ---: | ---: | ---: |
| 超宽截图 | 4/6 | 6/6 | 6/6 | 6/6 |
| 箱线图 | 2/4 | 1/4 | 4/4 | 4/4 |
| 其他专业图表 | 2/6 | 4/6 | 4/6 | 4/6 |
| 合计 | 8/16 | 11/16 | 14/16 | 14/16 |

| 资源 | Base/224 | NaFlex |
| --- | ---: | ---: |
| 视觉向量数 | 86 | 22 |
| 视觉索引 | 376 KiB | 104 KiB |
| 模型文件 | 393.25 MiB | 474.95 MiB |
| 建索引耗时 | 11.67 s | 12.40 s |
| 建索引 CPU | 32.59 s | 43.42 s |
| 建索引峰值内存 | 182.00 MiB | 348.58 MiB |
| 查询中位耗时 | 3.46 s | 3.41 s |
| 查询中位 CPU | 3.55 s | 3.97 s |
| 查询中位峰值内存 | 608.25 MiB | 414.98 MiB |
| 16 次查询中最高内存峰值 | 609.92 MiB | 415.02 MiB |

流程画布和多面板仪表盘都从第 2 升到第 1，ROC 和等高线也有同样提升。红蓝并列箱线图从第 1 降到第 2。甘特图从前 10 之外升到第 6，瀑布图从第 10 升到第 5，两项仍落在前 3 之外。

当前随应用提供的 ONNX Runtime 1.22.0 另外测得 Base/224 Top-1 为 7/16、Top-3 为 13/16。该运行时在 NaFlex INT8 的 8-bit `MatMulNBits` 算子上报错。同一运行时对照表的两列均使用 1.31.0，避免把推理运行时差异算成模型收益。[ONNX Runtime 1.31.0](https://github.com/microsoft/onnxruntime/releases/tag/v1.31.0)

默认继续使用 Base/224 整图与分块。NaFlex 在本组超宽截图的首位精度、索引体积和查询内存上有收益，整组前 3 召回持平，箱线图首位命中下降，建索引开销和模型文件增加。样本以合成视觉结构为主，结论适用于这批样本和这一 CPU。把 NaFlex 用作超宽图的候选方案前，还需要真实截图留出集，以及按图片比例路由后对混排和索引复用的验证。

## 复验

在 Windows 上将 CLI 及运行库复制到单独的测试目录，在该目录内使用 ONNX Runtime 1.31.0 CPU。准备 FFmpeg 和 ffprobe，以及 Python 的 Matplotlib、NumPy、Pillow、scikit-image。在 NaFlex 模型目录根目录保留 `tokenizer.json`，在 `onnx` 子目录保留两个 `*_int8.onnx` 与配套的两个 `*_int8.onnx_data`。从上述固定导出版本下载后，CLI 会校验五个文件。

```powershell
python scripts/benchmark-naflex.py --kb PATH_TO_KB --ffmpeg PATH_TO_FFMPEG --fixed FIXED_MODEL_DIR --naflex-int8 NAFLEX_MODEL_DIR --output comparison.json
kb vision-index --data-dir WORKSPACE --profile naflex-int8 --model-dir NAFLEX_MODEL_DIR
kb vision-search --data-dir WORKSPACE --query "超宽运维日志截图" --profile naflex-int8 --model-dir NAFLEX_MODEL_DIR --top-k 3
```

实验索引写到 `siglip2-naflex-int8-p576.sqlite3`。两种模型的向量由各自的检索配置读取，既有工作区可并行保留两种索引。
