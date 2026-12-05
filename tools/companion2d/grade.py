"""把底图的红棕毛色往照片的灰褐色调：降饱和、略压暗、色相往褐色偏一点。用法：grade.py 输入 输出"""
import sys
import numpy as np
from PIL import Image

im = np.asarray(Image.open(sys.argv[1]).convert("HSV")).astype(np.float32)
h, s, v = im[..., 0], im[..., 1], im[..., 2]
w = np.clip((s - 60) / 60, 0, 1) * ((s > 60) & ((h < 30) | (h > 240)))
out = np.stack([h + 4 * w, s * (1 - 0.30 * w), v * (1 - 0.10 * w)], -1).clip(0, 255).astype(np.uint8)
Image.fromarray(out, "HSV").convert("RGB").save(sys.argv[2])
