import sys
import numpy as np
from PIL import Image, ImageFilter
from PIL import ImageDraw

src = sys.argv[1]
im = np.asarray(Image.open(src).convert("RGB")).astype(np.float32)
bg = np.median(np.concatenate([im[:8].reshape(-1, 3), im[:, :8].reshape(-1, 3), im[:, -8:].reshape(-1, 3)]), 0)
d = np.sqrt(((im - bg) ** 2).sum(-1))
a = np.clip((d - 5) / 16, 0, 1)
# 只把和边框连通的"像背景"区域当背景，脸上的浅色毛不会被抠穿
near_bg = d < 12
def grow(seed, allowed):
    # 从边框开始在"像背景"的像素里逐步扩张，等价于连通域泛洪
    cur = seed & allowed
    while True:
        nxt = cur.copy()
        nxt[1:] |= cur[:-1]; nxt[:-1] |= cur[1:]; nxt[:, 1:] |= cur[:, :-1]; nxt[:, :-1] |= cur[:, 1:]
        nxt &= allowed
        if (nxt == cur).all(): return cur
        cur = nxt
seed = np.zeros_like(near_bg); seed[0] = seed[-1] = True; seed[:, 0] = seed[:, -1] = True
bgmask = grow(seed, near_bg)

a = np.where(bgmask, a, 1.0)
a = np.asarray(Image.fromarray((a * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))).astype(np.float32) / 255
a[-4:] = 1.0  # 底边是胸口截断处，保持实心
fg = np.where(a[..., None] > 0.02, (im - (1 - a[..., None]) * bg) / np.maximum(a[..., None], 0.02), im)
rgba = np.dstack([np.clip(fg, 0, 255), a * 255]).astype(np.uint8)
Image.fromarray(rgba, "RGBA").save(sys.argv[2])
print("bg", bg)
