# 本地视觉检索留出验收

使用同一组 20 张图和 16 个事先写好的中文查询。集合包含 10 张 scikit-image 示例照片、5 张用 Matplotlib 生成的专业图表和 5 张合成界面图。四张照片只作为干扰项。图片文件名为数字，扫描和检索时均关闭 OCR。测试统一使用离线 SigLIP 2 Base/224 INT8 权重和每题最多十个不同原件。Top-1 和 Top-3 表示命中数，MRR@10 为前十结果的平均倒数排名。[照片来源](https://scikit-image.org/docs/stable/api/skimage.data.html) · [SigLIP 2 模型](https://huggingface.co/google/siglip2-base-patch16-224)

| 预处理 | 索引区域数 | 照片 Top-1 / Top-3（6 题） | 图表 Top-1 / Top-3（5 题） | 界面 Top-1 / Top-3（5 题） | 总 Top-1 / Top-3（16 题） | MRR@10 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 整图拉伸到 224² | 20 | 5 / 6 | 2 / 4 | 4 / 5 | 11 / 15 | 0.818 |
| 整图等比缩小并填充 | 20 | 6 / 6 | 4 / 4 | 3 / 5 | 13 / 15 | 0.883 |
| 整图拉伸加重叠分块（当前默认） | 60 | 5 / 6 | 3 / 5 | 4 / 5 | 12 / 16 | 0.844 |
| 整图等比填充加重叠分块（试验） | 60 | 5 / 5 | 3 / 5 | 4 / 5 | 12 / 15 | 0.849 |

整图等比缩放提高了首位命中，但箱线图掉到第八。分块将箱线图提到第三。当前默认覆盖了全部前 3，等比整图加分块的试验中，硬币照片降到了第四，因此保留当前默认。在本组数据中，分块方案使用了三倍的向量条目和图像编码次数。样本规模还不足以估算真实图库中的平均效果。

箱线图容易被波形图抢到前面。设置界面的开关和文件管理器的规则网格也可能混淆。模型能找布局和图形类型，具体坐标、数值和控件意义仍需读取原件。下一组留出测试可专门覆盖超宽截图和科学图表，同时比较能处理可变分辨率、减少长宽比失真的 SigLIP 2 NaFlex。[SigLIP 2 NaFlex 说明](https://huggingface.co/docs/transformers/en/model_doc/siglip2)

复测入口为 [benchmark-visual-holdout.py](../scripts/benchmark-visual-holdout.py)。需要本机 FFmpeg、固定的 SigLIP 2 模型和 Python 的 Pillow、scikit-image、NumPy、Matplotlib。前三行可用开发版复测，第四行需通过 --fit-kb 指定试验版工作进程。
