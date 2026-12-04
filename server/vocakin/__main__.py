"""本地启动：uv run python -m vocakin [--host 127.0.0.1] [--port 7860]"""

import argparse

import uvicorn

from .app import create_app, mount_frontend
from .config import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="VocaKin 服务端")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()
    app = create_app(load_settings())
    mount_frontend(app)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
