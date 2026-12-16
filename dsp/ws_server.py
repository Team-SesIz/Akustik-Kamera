"""Beamforming -> web paneli köprüsü (fake_server.py'nin gerçek karşılığı).

Sesi bir kaynaktan alır, acam.Beamformer ile ısı haritası çıkarır, panelin beklediği JSON'u
({t, w, h, data} + ek olarak az, el) WebSocket'ten yayınlar. Panelde: Veri kaynağı -> WebSocket ->
ws://<adres>:8765 -> Bağlan. Panelde "Eşik" ayarını 0 yapın; to_display zaten eşikliyor.

Kaynaklar (birini seçin):
    --sim               Kartsız: hareketli sahte kaynak, gerçek beamformer'dan geçer
    --wav DOSYA         Kaydı gerçek zamanlı hızda döngüyle oynatır
    --watch KLASÖR      Parça parça yakalama: klasöre düşen her yeni WAV bir harita olur
    --stdin             Canlı ham akış: stdin'den aralıklı (interleaved) int16, --in-channels/--fs ile
                        ör. arecord -D hw:1 -c 4 -r 48000 -f S16_LE -t raw | python dsp/ws_server.py --stdin

Kurulum: pip install numpy websockets
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import numpy as np

import common
from acam import direction
from acam.sim import Impairments, band_noise, simulate_free_field


class Latest:
    """Üretici iş parçacığından yayın döngüsüne en son mesajı taşır."""

    def __init__(self):
        self.lock = threading.Lock()
        self.msg, self.seq = None, 0

    def put(self, msg: dict):
        with self.lock:
            self.msg, self.seq = json.dumps(msg, separators=(",", ":")), self.seq + 1

    def get(self):
        with self.lock:
            return self.msg, self.seq


def log_peak(msg: dict, state: dict, src: str = ""):
    now = time.time()
    if now - state.get("t", 0) >= 1.0:
        state["t"] = now
        print(f"  tepe az {msg['az']:+6.1f}°  el {msg['el']:+6.1f}°  {src}", flush=True)


# ------------------------------------------------------------------ üreticiler
def run_sim(args, mic_pos, out: Latest, stop: threading.Event):
    fs = args.fs
    bf = common.make_beamformer(args, fs, mic_pos)
    n = int(args.frame_ms * fs / 1000)
    rng = np.random.default_rng(0)
    st, t0 = {}, time.time()
    while not stop.is_set():
        t = time.time() - t0
        az, el = 25 * np.sin(0.4 * t), 8 * np.sin(0.7 * t)
        x = simulate_free_field(band_noise(n, fs, 3000, 10000, rng), 1.5 * direction(az, el), mic_pos, fs,
                                Impairments(snr_db=15), rng=rng)
        msg = common.heat_message(bf, bf.process(x), args.range_db, true_az=round(az, 2), true_el=round(el, 2))
        out.put(msg)
        log_peak(msg, st, f"(gerçek az {az:+6.1f}°  el {el:+6.1f}°)")
        stop.wait(max(0.0, args.frame_ms / 1000 - (time.time() - t0 - t)))


def run_wav(args, mic_pos, out: Latest, stop: threading.Event):
    x, fs = common.read_wav(args.wav)
    x = common.select_channels(x, args, mic_pos.shape[0])
    bf = common.make_beamformer(args, fs, mic_pos)
    n = int(args.frame_ms * fs / 1000)
    print(f"{args.wav}: {x.shape[1] / fs:.1f} s, döngüde oynatılıyor")
    st = {}
    while not stop.is_set():
        for start, fr in common.iter_frames(x, n, n):
            t = time.time()
            msg = common.heat_message(bf, bf.process(fr), args.range_db, pos_s=round(start / fs, 2))
            out.put(msg)
            log_peak(msg, st, f"(kayıtta {start / fs:5.1f} s)")
            if stop.wait(max(0.0, n / fs - (time.time() - t))):
                return


def run_watch(args, mic_pos, out: Latest, stop: threading.Event):
    d = Path(args.watch)
    d.mkdir(parents=True, exist_ok=True)
    seen = {p for p in d.glob("*.wav")} if not args.process_existing else set()
    sizes: dict[Path, int] = {}
    bfs: dict[int, object] = {}
    print(f"{d}/ izleniyor: yeni *.wav dosyaları işlenecek")
    while not stop.is_set():
        for p in sorted(d.glob("*.wav"), key=lambda q: q.stat().st_mtime):
            if p in seen:
                continue
            size = p.stat().st_size
            if sizes.get(p) != size:       # dosya hâlâ yazılıyor olabilir; bir tur bekle
                sizes[p] = size
                continue
            seen.add(p)
            try:
                x, fs = common.read_wav(p)
                x = common.select_channels(x, args, mic_pos.shape[0])
                bf = bfs.get(fs) or bfs.setdefault(fs, common.make_beamformer(args, fs, mic_pos))
                msg = common.heat_message(bf, bf.process(x), args.range_db, file=p.name)
                out.put(msg)
                print(f"  {p.name}: tepe az {msg['az']:+6.1f}°  el {msg['el']:+6.1f}°", flush=True)
            except (ValueError, SystemExit) as e:
                print(f"  {p.name}: atlandı ({e})", file=sys.stderr)
        stop.wait(0.2)


def run_stdin(args, mic_pos, out: Latest, stop: threading.Event):
    fs, ch = args.fs, args.in_channels or mic_pos.shape[0]
    bf = common.make_beamformer(args, fs, mic_pos)
    n = int(args.frame_ms * fs / 1000)
    nbytes = n * ch * 2
    src = sys.stdin.buffer
    print(f"stdin: {ch} kanal int16, {fs} Hz bekleniyor")
    st = {}
    while not stop.is_set():
        buf = src.read(nbytes)
        if not buf or len(buf) < nbytes:
            print("stdin bitti")
            return
        x = np.frombuffer(buf, "<i2").reshape(n, ch).T.astype(np.float32) / 32768
        x = common.select_channels(x, args, mic_pos.shape[0])
        msg = common.heat_message(bf, bf.process(x), args.range_db)
        out.put(msg)
        log_peak(msg, st)


# ------------------------------------------------------------------ WebSocket
async def serve(args, latest: Latest):
    import websockets

    clients = set()

    async def handler(ws):
        clients.add(ws)
        print(f"panel bağlandı ({len(clients)})")
        msg, _ = latest.get()
        if msg:
            await ws.send(msg)
        try:
            await ws.wait_closed()
        finally:
            clients.discard(ws)
            print(f"panel ayrıldı ({len(clients)})")

    async with websockets.serve(handler, args.host, args.port):
        print(f"ws://{args.host}:{args.port} dinleniyor (Ctrl+C ile durdur)")
        last = 0
        while True:
            msg, seq = latest.get()
            if seq != last and msg:
                last = seq
                websockets.broadcast(clients, msg)
            await asyncio.sleep(0.01)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--sim", action="store_true")
    src.add_argument("--wav")
    src.add_argument("--watch")
    src.add_argument("--stdin", action="store_true")
    p.add_argument("--fs", type=int, default=48000, help="--sim ve --stdin için örnekleme hızı")
    p.add_argument("--in-channels", type=int, default=None, help="--stdin: akıştaki kanal sayısı")
    p.add_argument("--frame-ms", type=float, default=100.0, help="kare uzunluğu ms (100 = 10 kare/sn)")
    p.add_argument("--process-existing", action="store_true", help="--watch: klasördeki eski dosyaları da işle")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    common.add_beamformer_args(p)
    args = p.parse_args()

    mic_pos = common.load_geometry(args)
    print(f"geometri: {Path(args.geometry).name} ({mic_pos.shape[0]} mik), bant {args.f_lo:.0f}–{args.f_hi:.0f} Hz, "
          f"ağırlık {args.weighting}, ızgara {args.grid}, FOV {args.hfov:.0f}°x{args.vfov:.0f}°")
    producer = run_sim if args.sim else run_wav if args.wav else run_watch if args.watch else run_stdin
    latest, stop = Latest(), threading.Event()

    def guarded():
        try:
            producer(args, mic_pos, latest, stop)
        except BaseException as e:  # SystemExit dahil: iş parçacığında sessizce kaybolmasın
            print(f"HATA (veri kaynağı durdu): {e}", file=sys.stderr, flush=True)

    th = threading.Thread(target=guarded, daemon=True)
    th.start()
    try:
        asyncio.run(serve(args, latest))
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
