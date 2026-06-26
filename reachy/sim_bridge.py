"""Local MJPEG bridge for the Reachy Mini simulator (the web app's SIM VIEW).

The MuJoCo sim renders to a native OS window that a browser can't embed. This
bridge loads the SAME MuJoCo scene, mirrors the live joint state read from the
running daemon, renders the robot offscreen, and serves an MJPEG stream that a
browser <img> (or the SIM VIEW iframe) displays. When the robot moves, the
readback changes and the stream tracks it.

LOCAL-ONLY by design: it serves plain HTTP on loopback. It only works when the
sim/daemon and the frontend run on the SAME machine over http (the hosted demo
serves the frontend over https and browsers won't embed a localhost http stream).
READ-ONLY: it only reads joint positions via the SDK, it never commands the
robot, takes no request input that reaches any sink, and binds 127.0.0.1.

Prereqs:  pip install reachy-mini[mujoco] pillow
Run:      python reachy/sim_bridge.py                 # http://127.0.0.1:6080
          python reachy/sim_bridge.py --port 6090 --fps 20
First start the daemon:  reachy-mini-daemon --sim --no-media
"""
from __future__ import annotations

import argparse
import io
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mujoco
import reachy_mini
from PIL import Image
from reachy_mini import ReachyMini

# Actuated joints, in the order get_current_joint_positions() returns its head
# tuple. These drive the model's position actuators (by name); stepping physics
# then settles the Stewart-platform passive joints via the equality constraints.
_ACTUATED = ["yaw_body", "stewart_1", "stewart_2", "stewart_3",
             "stewart_4", "stewart_5", "stewart_6"]
_ANTENNAS = ["right_antenna", "left_antenna"]

# Polls /frame.jpg client-side instead of relying on MJPEG multipart, which some
# browsers won't live-refresh inside an iframe. /stream stays available for
# direct <img> use; this page is what the SIM VIEW iframe loads.
_PAGE = (
    b"<!doctype html><html><head><meta charset=utf-8>"
    b"<title>Reachy Mini sim</title><style>"
    b"html,body{margin:0;height:100%;background:#1a1d27;overflow:hidden}"
    b"img{width:100%;height:100%;object-fit:contain;display:none}"
    b"#m{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;"
    b"color:#8a93a6;font:13px monospace;letter-spacing:1px}"
    b"</style></head><body>"
    b"<div id=m>connecting to sim...</div>"
    b"<img id=v alt=\"Reachy Mini simulator\">"
    b"<script>"
    b"var v=document.getElementById('v'),m=document.getElementById('m');"
    b"function t(){var i=new Image();"
    b"i.onload=function(){v.src=i.src;v.style.display='block';m.style.display='none';setTimeout(t,33);};"
    b"i.onerror=function(){v.style.display='none';m.style.display='flex';setTimeout(t,500);};"
    b"i.src='/frame.jpg?t='+Date.now();}"
    b"t();"
    b"</script></body></html>"
)


def _scene_path() -> str:
    base = os.path.dirname(reachy_mini.__file__)
    return os.path.join(base, "descriptions", "reachy_mini", "mjcf", "scene.xml")


class SimRenderer:
    """Renders the Reachy scene offscreen, mirroring live daemon joint state.
    Holds the latest JPEG behind a lock so any number of stream clients share
    one render loop. The render loop MUST run on the thread that owns the GL
    context (here: the main thread); HTTP handlers only read latest()."""

    def __init__(self, width: int, height: int, fps: int):
        self._model = mujoco.MjModel.from_xml_path(_scene_path())
        self._data = mujoco.MjData(self._model)
        self._w, self._h = width, height
        # the model's default offscreen framebuffer is 640x480; raise it so a
        # larger Renderer doesn't raise "image width > framebuffer width".
        self._model.vis.global_.offwidth = max(int(self._model.vis.global_.offwidth), width)
        self._model.vis.global_.offheight = max(int(self._model.vis.global_.offheight), height)
        # Multisample anti-aliasing for the offscreen render. Without it every
        # edge (and the floor grid) has hard jaggies that crawl/shimmer when the
        # robot moves — that is the eye strain, and the big quality gap vs the
        # native MuJoCo viewer (which is anti-aliased). Software GL (osmesa, used
        # in the Docker image) can be slow with MSAA, so back it off there.
        self._model.vis.quality.offsamples = 2 if os.environ.get("MUJOCO_GL", "").lower() == "osmesa" else 8
        self._camera = 0 if self._model.ncam > 0 else -1
        self.period = 1.0 / max(1, fps)
        # Drive the position actuators to the joint targets and step physics so
        # the Stewart-platform passive joints settle via the model's equality
        # constraints. A single mj_forward leaves the closed loop unsolved and
        # renders a sagged head; gravity is off so the (un-welded) base doesn't
        # fall while the actuators hold the pose.
        self._model.opt.gravity[:] = 0
        self._act_idx = {n: self._actuator_idx(n) for n in _ACTUATED + _ANTENNAS}
        dt = float(self._model.opt.timestep) or 0.002
        self._settle_steps = max(1, int(round(0.6 / dt)))         # first frame: settle from rest
        self._track_steps = max(1, int(round(self.period / dt)))  # later frames: ~real-time
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.connected = False
        self._shape_warned = False
        self._jpeg = self._encode(Image.new("RGB", (width, height), (26, 29, 39)))

    def _actuator_idx(self, name: str) -> int:
        aid = mujoco.mj_name2id(self._model, mujoco.mjtObj.mjOBJ_ACTUATOR, name)
        if aid < 0:
            # mj_name2id returns -1 for an unknown actuator; a silent mismatch
            # would drive the wrong joint and render a misleading pose. Fail loud
            # at startup instead (an SDK/MJCF change broke the mapping).
            raise ValueError(
                f"actuator '{name}' is missing from the Reachy MJCF "
                f"(SDK/model mismatch); refusing to render a misleading pose"
            )
        return int(aid)

    @staticmethod
    def _encode(img) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    def latest(self) -> bytes:
        with self._lock:
            return self._jpeg

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        """Render loop. Owns the GL context for its whole lifetime."""
        renderer = mujoco.Renderer(self._model, height=self._h, width=self._w)
        try:
            while not self._stop.is_set():
                try:
                    with ReachyMini() as rm:
                        self.connected = True
                        first = True
                        while not self._stop.is_set():
                            loop_start = time.perf_counter()
                            try:
                                head, ant = rm.get_current_joint_positions()
                            except Exception:
                                self.connected = False
                                break  # drop the connection and retry
                            # zip() would truncate silently if the SDK changed its
                            # tuple lengths; require an exact match, else hold the
                            # last targets (don't drive a partial/misleading pose).
                            if len(head) == len(_ACTUATED) and len(ant) == len(_ANTENNAS):
                                for n, v in zip(_ACTUATED, head):
                                    self._data.ctrl[self._act_idx[n]] = v
                                for n, v in zip(_ANTENNAS, ant):
                                    self._data.ctrl[self._act_idx[n]] = v
                            elif not self._shape_warned:
                                self._shape_warned = True
                                print(f"[sim-bridge] unexpected joint readback shape "
                                      f"(head={len(head)}, antennas={len(ant)}); the SDK "
                                      f"may have changed — holding the last pose")
                            # settle the parallel linkage on the first frame, then
                            # step ~real-time per frame so the render tracks motion
                            steps = self._settle_steps if first else self._track_steps
                            first = False
                            for _ in range(steps):
                                mujoco.mj_step(self._model, self._data)
                            renderer.update_scene(self._data, camera=self._camera)
                            jpeg = self._encode(Image.fromarray(renderer.render()))
                            with self._lock:
                                self._jpeg = jpeg
                            # pace to the target fps using the actual work time,
                            # so render+step+encode overhead doesn't drop the rate
                            time.sleep(max(0.0, self.period - (time.perf_counter() - loop_start)))
                except Exception:
                    # daemon down / not reachable: keep serving the last frame
                    self.connected = False
                    time.sleep(1.0)
        finally:
            renderer.close()


class _Handler(BaseHTTPRequestHandler):
    renderer: SimRenderer = None  # set on the class before serving

    def log_message(self, *_args) -> None:  # keep the console quiet
        pass

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # client aborted the snapshot/HTML response mid-write — shrug it off,
            # same as the /stream handler does.
            return

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                while True:
                    frame = self.renderer.latest()
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode())
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
                    time.sleep(self.renderer.period)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
        elif path == "/frame.jpg":
            self._send(200, "image/jpeg", self.renderer.latest())
        elif path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", _PAGE)
        else:
            self._send(404, "text/plain; charset=utf-8", b"not found")


def main() -> None:
    ap = argparse.ArgumentParser(description="Reachy Mini sim view MJPEG bridge")
    ap.add_argument("--host", default="127.0.0.1")  # loopback only
    ap.add_argument("--port", type=int, default=6080)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--width", type=int, default=1280)   # 16:9 720p to fill the SIM VIEW frame sharply
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"[sim-bridge] WARNING: binding non-loopback host {args.host!r} — the "
              f"live sim view will be reachable from your network, not just this machine")

    sim = SimRenderer(args.width, args.height, args.fps)
    _Handler.renderer = sim
    httpd = ThreadingHTTPServer((args.host, args.port), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"[sim-bridge] live view on http://{args.host}:{args.port}/  "
          f"(stream /stream, snapshot /frame.jpg) — start the daemon with "
          f"`reachy-mini-daemon --sim --no-media`")
    try:
        sim.run()  # render loop on the main thread (owns the GL context)
    except KeyboardInterrupt:
        pass
    finally:
        sim.stop()
        httpd.shutdown()


if __name__ == "__main__":
    main()
