# 图片与视频证据

桌面「数据源 → 添加目录」默认包含所有支持的文件类型。在「高级扫描设置 → 导入文件类型」逐项勾选或取消。PNG 和 JPEG 使用内置解码器。WebP、音频和视频（MP4、M4V、MOV、MKV、WebM）需要在本机安装 [FFmpeg 和 ffprobe](https://ffmpeg.org/download.html)，让应用能从系统路径找到它们，也可设置 `KB_FFMPEG_PATH` 和 `KB_FFPROBE_PATH` 指向可信的本地可执行文件。开发版安装包尚未附带 FFmpeg。

图片索引含整图，长边超过 2048 像素时加有重叠的局部区域。视频会为检测到的镜头保存起止位置和代表帧，也会把嵌入式文本字幕索引成带时间范围的证据。每个结果可按文件名检索。配置本地 Tesseract 后，也可以在文本检索中查找图和帧中可识别的文字。

## 按画面查找

SigLIP 2 Base/224 的模型输入为 224 × 224。应用把整图或裁出的区域用双三次插值缩放到该尺寸，长边超过 2048 像素时同时保留重叠分块。原件尺寸和裁切坐标随引用保存。[缩放与分块评测](validation-visual-holdout.md) · [NaFlex 对照](validation-naflex.md) · [文字、图像、视频与语音的混合召回](validation-mixed-media.md)

启用视觉模型后，扫描图片或视频会自动在后台更新视觉索引。可在「数据源」查看状态，或在高级扫描设置里点击「重新检查视觉索引」。回到「知识检索」，选择「按画面找图」，输入如「雪山和湖泊」或「蓝色柱状图」。来源下拉列表同样适用。第二次更新时复用未修改文件的视觉向量。视觉模型和索引是可选项，工作区已有的 E5 索引继续用于文字。

需要一起找文档、群聊、图片、录音或视频片段时，选择「多模态」。应用把文字和视觉匹配与原件中的已验证关系合并。LLM 重排可在同一页按次开启。[多模态检索与关系路径](multimodal-retrieval.md)

本地默认采用 Google SigLIP 2 Base/224 的 INT8 ONNX 双编码器。它适合中文和英文文本找图，模型许可为 Apache 2.0，可复用应用附带的 ONNX Runtime。首次构建会下载约 412 MB 并校验固定版本的 SHA-256。CPU 推理使用 768 维归一化向量。索引保存在各批的 SQLite 文件中，查询合并结果后校验实际原件。当前采用有界候选的精确相似度扫描，百万视觉对象的近似向量索引和冷热门路由留作单独验收。[Google 模型卡](https://huggingface.co/google/siglip2-base-patch16-224) · [固定的量化 ONNX 导出](https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/tree/ba1f3b0843f24bc5417d38e19c37b287d719b2f4/onnx)

视觉向量适合查找场景、物体及图表类型。表格文字和图例由 OCR 提供辅助定位。精读坐标轴、跨图比较和解释流程图时，可将实际选中的证据交给视觉语言模型，对关键数值再回读原图。需要完全离线的精读时，可评估 Qwen3-VL-2B-Instruct，通过兼容的本地推理端点接入。大批量生成摘要前，应先对中文专业图表和截图验证质量与资源成本。[Qwen3-VL 模型卡](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct)

## 视频和多图问答

长视频先缩小画面并采样，再检测画面突变。镜头引用保留起止位置及代表帧。短视频、未测出明显切换或检测预算耗尽时使用固定帧采样。内嵌文本字幕和同目录同名的外置字幕均按时间区间进入文字索引，例如将 meeting.mp4、meeting.srt 或 meeting.vtt 放在一起。引用可查看对应视频画面，外置字幕引用同时校验字幕和视频。只改字幕也会触发分批增量更新。[FFmpeg 场景过滤](https://ffmpeg.org/ffmpeg-filters.html#select_002c-aselect) · [SRT](https://www.loc.gov/preservation/digital/formats/fdd/fdd000569.shtml) · [WebVTT](https://www.w3.org/TR/webvtt/)

## 会议录音和本地语音转写

在线安装时选择语音转写，或在「通用设置」中下载并启用。Windows x64 默认安装 CPU 版 whisper.cpp 1.8.3 和量化的多语 Whisper Base。首次按需下载约 64 MB，程序验证模型和运行包的 SHA-256。启用后重新扫描录音目录。已登记的视频来源扫描后，没有可用文本字幕的视频也会转写。解析、语音识别与原音回放均在本机处理。[whisper.cpp 1.8.3](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.8.3) · [固定模型转换](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1)

索引按 3 分钟窗口处理，单个录音或音轨可达 6 小时。条目显示「本地转写」、模型和原始时间范围，从「核对原文」可以播放该片段。转写属于派生证据，专有名词、数字、多人重叠语音和长录音窗口边界应以原音为准。当前支持单音轨和自动语种检测，也可用环境变量 KB_WHISPER_LANGUAGE 固定语种。外置字幕配对按相同文件名主干进行，语言后缀和独立字幕目录留在后续。

每个窗口转写完成即在工作区保存检查点。重新扫描时，程序解码并核对该窗口的音频和转写配置，复用仍然匹配的结果。整个文件校验通过并发布后，检索才会看到新版转写。若在普通扫描期间退出，重新扫描该来源即可接续。分批来源由后台扫描继续处理。部分录音被剪掉、插入音频导致后续时间偏移时，受影响窗口可能需要重算。

普通扫描和分批扫描都用 Windows 上的 FFmpeg 和实际 Whisper Base 验证了四个 3 分钟窗口。进程在完成前两段后被强制关闭，续扫复用两段并新转写两段。随后只修改第三段，增量扫描复用其余三段。更新后的引用可回放对应原音。[复验脚本](../scripts/verify-speech-resume.py)

自动维护会跳过机器转写条目，录音检索结果仍可由用户回听核对。索引记录转写模型和原音位置。

## 多图问答

「核对原文」支持单图预览问答。「用多张图提问」允许确认最多四张证据。程序会在发送前重新核对各张图的对象、来源和版本，逐条保留模型返回的引用。未知图像标签和缺少引用的结论会被拒绝，模型可以明确表达不确定。图像是否真正支持结论，仍可通过相应的原图判断。扫描、视觉索引和预览均在本机处理。只有点击发送才向「LLM 配置」中的服务传图。[Chat Completions 图像输入](https://developers.openai.com/api/docs/guides/images-vision?api-mode=chat) · [Responses 图像输入](https://developers.openai.com/api/docs/guides/images-vision?api-mode=responses) · [Anthropic 图像输入](https://platform.claude.com/docs/en/build-with-claude/vision)

```powershell
kb visual-evidence --data-dir WORKSPACE --object-id ID --file-version 1
kb speech-prepare
kb audio-evidence --data-dir WORKSPACE --object-id ID --file-version 1
kb visual-answer --data-dir WORKSPACE --object-id ID --file-version 1 --question "图里有哪些异常？" --share-visual yes
kb vision-index --data-dir WORKSPACE
kb vision-search --data-dir WORKSPACE --query "没有文字的蓝色柱状图"
kb visual-answer --data-dir WORKSPACE --references '[["visual-ID1",1],["visual-ID2",2]]' --question "比较两张图" --share-visual yes
```

原件留在来源目录。索引保存文本、定位和哈希，核对时重新从授权原件渲染缩略图。图片上限 64 MiB，视频上限 16 GiB，单帧解码上限 64 Mi 像素，预览长边最多 1024 像素。原件哈希流式计算，改变版本后旧引用会失效。单个文件的解析失败进入扫描报告。

## 后续开发

- 对照片、截图、流程图、科学图表和困难反例做独立留出测试，调节 E5/OCR、SigLIP 与本地视觉模型的组合。增加以图找图和大库近似向量检索。
- 增加渐变剪辑、重复画面、大视频采样缓存和外置多语字幕配对。验证窗口重叠、多人录音和转写置信度。
- 为宿主 MCP 增加按工作区权限回读视觉证据的能力，单独控制原件传出权限和大小。视觉向量可以从原件重建，分片备份和迁移仍待完整验收。
- 将视觉 OCR 与模型生成的描述区分存储，记录生成模型及派生证据。判断图中的文字是哪个时间和版本的材料后，再参与图关系或冲突判断。
- 为安装包增加可选解码组件和更新渠道，分别验证 Windows 安装、解码器版本升级、EXIF 方向、异常媒体及解码资源上限。
