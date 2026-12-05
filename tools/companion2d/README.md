# 2D 伙伴帧图生成

BengBeng 的 2D 形象由这里的脚本生成。脚本读取仓库根目录 `.env` 里的 `OPENAI_API_KEY`，用 server 的虚拟环境运行。原型照片属于发起人家庭，只放在本机，不进仓库。

1. `gen_real.py 仓库目录 照片目录 输出.png`：用照片生成正面写实底图（纯灰背景）。
2. `grade.py 底图 调色后.png`：毛色往照片方向调。
3. `gen_frames_real.py 仓库目录 调色后.png 帧目录`：只重绘嘴和眼睛，生成 5 个帧。合成时鼻子始终用底图，并按过渡带校色。
4. `matte.py 输入 输出`：抠掉灰背景（从边框连通扩张，脸上的浅色毛不会被抠穿）。底图和每个帧各跑一次。
5. `export.py 抠图目录 web/public/companions/bengbeng`：导出底图和局部帧。

嘴、眼、鼻的坐标是按这张底图量的。换了底图要重新量，并同步改 `gen_frames_real.py`、`export.py` 和 `web/src/companion/registry.ts`。
