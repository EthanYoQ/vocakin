"""把抠好背景的底图和各帧导出成网页用的 webp。局部帧只保留嘴、眼区域，框要和 web/src/companion/registry.ts 里的一致。
用法：export.py 抠图目录 输出目录"""
import sys
from PIL import Image

src, out = sys.argv[1:3]
MOUTH = (336, 646, 736, 1024)
EYES = (310, 440, 724, 616)
Image.open(f"{src}/base.png").save(f"{out}/base.webp", quality=86, method=6)
for name, box in [("mouth_mid", MOUTH), ("mouth_open", MOUTH), ("mouth_o", MOUTH), ("eyes_closed", EYES), ("eyes_happy", EYES)]:
    Image.open(f"{src}/{name}.png").crop(box).save(f"{out}/{name}.webp", quality=86, method=6)
