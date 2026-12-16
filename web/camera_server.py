"""
Kamera akış sunucusu (MJPEG) — UNO Q'nun Linux tarafında çalışır.

USB kamerayı okuyup http://<kart-adresi>:8080/stream adresinden yayınlar.
Panelde Kamera kaynağı -> "UNO Q kamerası (ağ akışı)" seçilince bu akış görünür.
Bilgisayarda da (laptop kamerasıyla) aynı şekilde test edilebilir.

Kurulum:  pip install opencv-python
Çalıştır: python camera_server.py            (varsayılan kamera 0)
          python camera_server.py 1          (başka kamera)
"""
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

CAM_INDEX = int(sys.argv[1]) if len(sys.argv) > 1 else 0
PORT = 8080
WIDTH, HEIGHT, FPS = 640, 480, 15

latest_jpeg = None
lock = threading.Lock()


def capture_loop():
    global latest_jpeg
    cap = cv2.VideoCapture(CAM_INDEX)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
    if not cap.isOpened():
        print(f"Kamera {CAM_INDEX} açılamadı")
        return
    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.1)
            continue
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            with lock:
                latest_jpeg = buf.tobytes()
        time.sleep(1 / FPS)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/stream":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Access-Control-Allow-Origin", "*")  # panelde ekran görüntüsü için
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            while True:
                with lock:
                    jpg = latest_jpeg
                if jpg:
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(jpg)}\r\n\r\n".encode())
                    self.wfile.write(jpg + b"\r\n")
                time.sleep(1 / FPS)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=capture_loop, daemon=True).start()
    print(f"Kamera akışı: http://localhost:{PORT}/stream (Ctrl+C ile durdur)")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
