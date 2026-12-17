"""Prepare the disposable loopback front door using the real Caddy routes."""

import argparse
from pathlib import Path
import socket


ROOT = Path(__file__).resolve().parents[2]
CADDY_IMAGE = "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"


def prepare_proxy(folder):
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    routes = (ROOT / "deploy/predict.Caddyfile").read_text()
    routes = routes.replace("predict.dock108.dev {", "http://:18080 {").replace(
        "https://predict.dock108.dev", url
    )
    (folder / "Caddyfile").write_text("{\n\tadmin off\n}\n" + routes)
    (folder / "proxy.yml").write_text(
        f"""services:
  replay_proxy:
    image: {CADDY_IMAGE}
    network_mode: bridge
    ports: ["127.0.0.1:{port}:18080"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./proxy:/run/predict-owner-proxy:ro
"""
    )
    return url


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(prepare_proxy(parser.parse_args().folder))
