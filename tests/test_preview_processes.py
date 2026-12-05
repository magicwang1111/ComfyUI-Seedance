"""Concurrent Preview Video downloads from separate processes never overwrite each other.

Each child process is its own ComfyUI-like instance sharing one output folder.
All of them compute the same next counter from ``get_save_image_path`` and then
download a different video at the same time. Every file must end up intact,
under its own name, with nothing left half-written.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMFYUI_ROOT = REPO_ROOT.parents[1]

CHILD = r'''
import os, sys, json, time
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import importlib
nodes = importlib.import_module("py.nodes")
folder, url, start = sys.argv[3], sys.argv[4], float(sys.argv[5])
client_module = importlib.import_module("py.api.client")
with mock.patch.object(nodes.folder_paths, "get_save_image_path", return_value=(folder, "clip", 1, "", None)), \
     mock.patch.object(nodes, "_runtime_client") as runtime:
    client = client_module.Client("unit", timeout=10, base_url="http://127.0.0.1")
    runtime.return_value.__enter__.return_value = client
    while time.time() < start:
        time.sleep(0.001)
    result = nodes.PreviewVideoNode().run(url, "clip", True)
print(json.dumps({"path": result["result"][0]}))
'''


class Slow(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        body = (self.path.strip("/") * 20000).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        # Several chunks, so the downloads really overlap.
        for start in range(0, len(body), 8192):
            self.wfile.write(body[start:start + 8192])
            self.wfile.flush()


class PreviewProcessTests(unittest.TestCase):
    def test_six_processes_downloading_at_once_keep_six_intact_files(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
                   PYTHONIOENCODING="utf-8")

        with tempfile.TemporaryDirectory() as folder:
            import time
            start = time.time() + 8  # every child has imported before this
            names = [f"video{index}" for index in range(6)]
            children = [subprocess.Popen(
                [sys.executable, "-c", CHILD, str(COMFYUI_ROOT), str(REPO_ROOT), folder, f"{base}/{name}",
                 str(start)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) for name in names]
            paths = {}
            for name, child in zip(names, children):
                out, err = child.communicate(timeout=120)
                self.assertEqual(0, child.returncode, err.decode("utf-8", "replace")[-2000:])
                paths[name] = json.loads(out.decode().strip().splitlines()[-1])["path"]

            self.assertEqual(6, len(set(paths.values())), "every download got its own file")
            for name, path in paths.items():
                self.assertEqual((name * 20000).encode(), Path(path).read_bytes(), name)
            self.assertEqual([], list(Path(folder).glob("*.part")), "nothing half-written left")
            self.assertEqual(6, len(list(Path(folder).iterdir())))


if __name__ == "__main__":
    unittest.main()
