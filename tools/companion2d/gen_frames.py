import base64, io, sys
import concurrent.futures as cf
from pathlib import Path
import numpy as np
from dotenv import dotenv_values
from openai import OpenAI
from PIL import Image, ImageDraw, ImageFilter

import json

# 用法：gen_frames.py 仓库目录 底图 帧目录 配置.json [只生成的帧,逗号分隔]
# 配置里写 animal（提示词里的称呼，如 "husky"）、mouth / nose / eyes 的椭圆框（底图像素坐标）
repo, base_path, outdir, cfg_path = sys.argv[1:5]
only = sys.argv[5].split(",") if len(sys.argv) > 5 else None
cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
A = cfg["animal"]
LID = cfg.get("lid", "")  # 眼皮颜色提示，例如黑猫要写明眼皮也是纯黑毛
c = OpenAI(api_key=dotenv_values(Path(repo) / ".env")["OPENAI_API_KEY"])
base = Image.open(base_path).convert("RGB")
B = np.asarray(base).astype(np.float32)
out = Path(outdir); out.mkdir(exist_ok=True)

MOUTH = [tuple(cfg["mouth"])]
NOSE = tuple(cfg["nose"])
EYES = [tuple(b) for b in cfg["eyes"]]

def shape(boxes, cut_nose):
    m = Image.new("L", base.size, 0); d = ImageDraw.Draw(m)
    for b in boxes: d.ellipse(b, fill=255)
    if cut_nose: d.ellipse(NOSE, fill=0)
    return m

def blend_mask(boxes, cut_nose):
    m = shape(boxes, False).filter(ImageFilter.GaussianBlur(14))
    m = np.asarray(m).astype(np.float32) / 255
    if cut_nose:
        # 鼻子永远用底图，切换帧时鼻子不跳
        n = Image.new("L", base.size, 0); ImageDraw.Draw(n).ellipse(NOSE, fill=255)
        n = np.asarray(n.filter(ImageFilter.GaussianBlur(5))).astype(np.float32) / 255
        m = m * (1 - n)
    return m

def run(name, boxes, prompt, cut_nose):
    api_mask = Image.new("RGBA", base.size, (0, 0, 0, 255))
    api_mask.putalpha(Image.eval(shape(boxes, cut_nose), lambda v: 255 - v))
    bi, bm = io.BytesIO(), io.BytesIO()
    base.save(bi, "PNG"); api_mask.save(bm, "PNG"); bi.name, bm.name = "base.png", "mask.png"; bi.seek(0); bm.seek(0)
    r = c.images.edit(model="gpt-image-2.6-sunburst", image=bi, mask=bm, prompt=prompt, size="1024x1024", quality="high")
    gen = Image.open(io.BytesIO(base64.b64decode(r.data[0].b64_json))).convert("RGB").resize(base.size)
    gen.save(out / f"raw_{name}.png")
    G = np.asarray(gen).astype(np.float32)
    M = blend_mask(boxes, cut_nose)
    band = (M > 0.05) & (M < 0.6)
    G = np.clip(G * (B[band].mean(0) / G[band].mean(0)), 0, 255)
    Image.fromarray((G * M[..., None] + B * (1 - M[..., None])).astype(np.uint8)).save(out / f"{name}.png")
    print("ok", name)

keep = "Keep everything else exactly identical: same animal, same fur colors and texture, same lighting, same framing and size. Photorealistic."
jobs = {
 "mouth_mid": (MOUTH, f"The {A}'s mouth is half open as if talking, lower jaw slightly dropped, showing a dark mouth interior and a little of its pink tongue. Natural and friendly, teeth barely visible or hidden, no fangs, no shadow halo. {keep}", True),
 "mouth_open": (MOUTH, f"The {A} is happily open-mouthed like saying 'ah': lower jaw dropped, pink tongue visible resting in the mouth, a friendly smile. No prominent fangs, no shadow halo. {keep}", True),
 "mouth_o": (MOUTH, f"The {A}'s mouth is slightly open in a small rounded shape as if saying 'oo', lips relaxed forward, dark mouth interior, no teeth showing. {keep}", True),
 "eyes_closed": (EYES, f"The {A} has both eyes gently closed in a blink, natural furred eyelids, same eyeliner and fur around the eyes. {LID} {keep}", False),
 "eyes_happy": (EYES, f"The {A}'s eyes are happily squinting as when a pet is smiling contentedly, eyelids relaxed and narrowed into soft crescents. {LID} {keep}", False),
}
with cf.ThreadPoolExecutor(5) as ex:
    for f in [ex.submit(run, n, *v) for n, v in jobs.items() if not only or n in only]: f.result()
