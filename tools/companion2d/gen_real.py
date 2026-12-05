import base64, sys
from pathlib import Path
from dotenv import dotenv_values
from openai import OpenAI

repo, refs, out = sys.argv[1:4]
c = OpenAI(api_key=dotenv_values(Path(repo) / ".env")["OPENAI_API_KEY"])
prompt = """A realistic studio photograph of THIS exact dog from the reference photos (red-brown and white Siberian husky).
Faithful to this individual dog: deep chocolate-red coat (not orange), white face mask with the narrow white stripe up the
forehead, light eyebrow patches, white muzzle and cheeks, fluffy white chest ruff, upright ears with pale inner fur,
amber-brown eyes with thin dark eyeliner, pinkish-brown nose. Real fur, natural proportions, not a toy, not a cartoon.
Calm friendly expression, mouth closed with a gentle natural smile. Front view facing the camera directly like a video call,
head and upper chest only, centered and symmetric, whole head including ear tips inside the frame with generous empty margin above the ears.
Soft even studio light. Background: flat plain solid pale grey #EDEDED, no gradient, no vignette. No collar, no text, no props."""
files = [open(Path(refs) / n, "rb") for n in ("front.jpg", "smile.jpg", "side.jpg")]
r = c.images.edit(model="gpt-image-2.6-sunburst", image=files, prompt=prompt, size="1024x1024", quality="high")
Path(out).write_bytes(base64.b64decode(r.data[0].b64_json))
print("ok", out)
