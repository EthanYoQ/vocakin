"""把抠好背景的底图和各帧导出成网页用的 webp。局部帧只保留嘴、眼区域（配置里的椭圆框外扩羽化宽度）。
用法：export.py 抠图目录 输出目录 配置.json
最后一行打印 registry.ts 里要填的 mouth / eyes 框。"""
import json
import sys
from pathlib import Path
from PIL import Image

src, out, cfg_path = sys.argv[1:4]
cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
PAD = 30  # gen_frames.py 合成时高斯羽化 14px，留足余量


def outer(boxes, size):
    x0 = min(b[0] for b in boxes) - PAD
    y0 = min(b[1] for b in boxes) - PAD
    x1 = max(b[2] for b in boxes) + PAD
    y1 = max(b[3] for b in boxes) + PAD
    return (max(0, x0), max(0, y0), min(size, x1), min(size, y1))


base = Image.open(f"{src}/base.png")
size = base.size[0]
MOUTH = outer([cfg["mouth"]], size)
EYES = outer(cfg["eyes"], size)
Path(out).mkdir(parents=True, exist_ok=True)
base.save(f"{out}/base.webp", quality=86, method=6)
for name, box in [("mouth_mid", MOUTH), ("mouth_open", MOUTH), ("mouth_o", MOUTH), ("eyes_closed", EYES), ("eyes_happy", EYES)]:
    Image.open(f"{src}/{name}.png").crop(box).save(f"{out}/{name}.webp", quality=86, method=6)
wh = lambda b: [b[0], b[1], b[2] - b[0], b[3] - b[1]]
print(f"size: {size}, mouth: {wh(MOUTH)}, eyes: {wh(EYES)}")
