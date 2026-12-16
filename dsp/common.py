"""dsp/ betiklerinin ortak parçaları: acam'ı bulma, WAV okuma/yazma, beamformer kurulumu.

acam paketi Team-SesIz/microphone-simulations reposunda. Şu sırayla aranır:
    1. ACAM_PATH ortam değişkeni (microphone-simulations klasörü)
    2. Bu reponun içinde: Akustik-Kamera/microphone-simulations
    3. Yanında: ../microphone-simulations
Çalışma anında yalnızca numpy gerekir (ws_server.py için ayrıca websockets).
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
import time
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent


def _find_acam_root() -> Path:
    cands = [os.environ.get("ACAM_PATH"),
             _HERE.parent / "microphone-simulations",
             _HERE.parent.parent / "microphone-simulations"]
    for c in cands:
        if c and (Path(c) / "acam" / "__init__.py").is_file():
            return Path(c).resolve()
    raise SystemExit(
        "acam bulunamadı. microphone-simulations reposunu bu reponun içine ya da yanına klonlayın "
        "veya ACAM_PATH=/yol/microphone-simulations ayarlayın.")


ACAM_ROOT = _find_acam_root()
if str(ACAM_ROOT) not in sys.path:
    sys.path.insert(0, str(ACAM_ROOT))

from acam import Beamformer, BeamformerConfig, GridConfig, geometry, to_display  # noqa: E402

# 4 mikrofonlu MVP dizisi (üçgen + merkez, r = 8 cm). Kanal sırası: merkez, üst, sol-alt, sağ-alt.
DEFAULT_GEOMETRY = ACAM_ROOT / "layout_search" / "configs" / "geometry_tri8_perfboard.json"


# ------------------------------------------------------------------ WAV
def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Çok kanallı WAV okur. Dönüş: ([M, N] float32, örnekleme hızı).

    PCM 8/16/24/32 bit ve float 32/64 bit; WAVE_FORMAT_EXTENSIBLE dahil.
    INMP441 verisini 32 bit yuvada (24 bit veri) yazmak da olur: ölçek önemsiz, PHAT zaten normalize eder.
    """
    data = Path(path).read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"{path}: WAV dosyası değil")
    pos, fmt, raw = 12, None, None
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            raw = body
        pos += 8 + size + (size & 1)
    if fmt is None or raw is None:
        raise ValueError(f"{path}: fmt ya da data bölümü yok")
    tag, ch, fs, _, block, _bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == 0xFFFE:  # extensible: gerçek biçim alt GUID'in ilk iki baytında
        tag = struct.unpack("<H", fmt[24:26])[0]
    width = block // ch
    n = len(raw) // block
    raw = raw[:n * block]
    if tag == 3:
        x = np.frombuffer(raw, "<f4" if width == 4 else "<f8").astype(np.float32)
    elif tag == 1:
        if width == 1:
            x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
        elif width == 2:
            x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
        elif width == 3:
            b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
            v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
            v = np.where(v >= 1 << 23, v - (1 << 24), v)
            x = v.astype(np.float32) / (1 << 23)
        elif width == 4:
            x = (np.frombuffer(raw, "<i4").astype(np.float64) / 2 ** 31).astype(np.float32)
        else:
            raise ValueError(f"{path}: desteklenmeyen örnek genişliği {width} bayt")
    else:
        raise ValueError(f"{path}: desteklenmeyen WAV biçimi {tag}")
    return x.reshape(n, ch).T.copy(), fs


def write_wav(path: str | Path, x: np.ndarray, fs: int) -> None:
    """[M, N] diziyi 16 bit PCM WAV olarak yazar (en yüksek değer 0,9'a ölçeklenir)."""
    x = np.asarray(x, dtype=np.float64)
    x = x / (np.abs(x).max() + 1e-12) * 0.9
    pcm = np.round(x.T * 32767).astype("<i2").tobytes()
    ch = x.shape[0]
    hdr = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    hdr += b"fmt " + struct.pack("<IHHIIHH", 16, 1, ch, fs, fs * ch * 2, ch * 2, 16)
    hdr += b"data" + struct.pack("<I", len(pcm))
    Path(path).write_bytes(hdr + pcm)


# ------------------------------------------------------------------ beamformer
class StftPhatBeamformer(Beamformer):
    """STFT-PHAT: her blok ayrı ayrı normalize edilip sonra ortalanır.

    acam'daki "phat" önce ortalayıp sonra normalize eder (CSM-PHAT). layout_search raporuna göre
    STFT-PHAT kısmi bantta daha az hata verir ve CSM'nin PSD olmasını korur. Deneme amaçlı seçenek.
    """

    def csm(self, frame: np.ndarray) -> np.ndarray:
        nfft, hop = self.cfg.nfft, self.cfg.nfft // 2
        frame = np.asarray(frame, dtype=np.float32)
        if frame.shape[0] != self.M:
            raise ValueError(f"{self.M} kanal bekleniyordu, {frame.shape[0]} geldi")
        n_blocks = 1 + (frame.shape[1] - nfft) // hop
        if n_blocks < 1:
            raise ValueError(f"Kare en az {nfft} örnek olmalı")
        idx = np.arange(nfft)[None, :] + hop * np.arange(n_blocks)[:, None]
        X = np.fft.rfft(frame[:, idx] * self.window, axis=-1)[..., self.bins]   # [M, B, F]
        X = X / (np.abs(X) + 1e-12)
        R = np.einsum("mbf,nbf->fmn", X, X.conj()) / n_blocks
        return R.astype(np.complex64)


def add_beamformer_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("beamformer")
    g.add_argument("--geometry", default=str(DEFAULT_GEOMETRY),
                   help="mikrofon konumları JSON (mics_m). Varsayılan: tri8_perfboard (4 mik)")
    g.add_argument("--f-lo", type=float, default=3000.0, help="bant alt sınırı Hz (varsayılan 3000)")
    g.add_argument("--f-hi", type=float, default=10000.0, help="bant üst sınırı Hz (varsayılan 10000)")
    g.add_argument("--nfft", type=int, default=512)
    g.add_argument("--weighting", choices=["phat", "stft-phat", "none"], default="phat",
                   help="phat = acam varsayılanı (CSM-PHAT); stft-phat = blok bazlı PHAT (deneme)")
    g.add_argument("--focus", type=float, default=None,
                   help="odak mesafesi (m). Verilmezse uzak alan. 1 m'den yakın kaynaklarda verin")
    g.add_argument("--hfov", type=float, default=60.0, help="kameranın yatay görüş açısı (derece)")
    g.add_argument("--vfov", type=float, default=45.0, help="kameranın dikey görüş açısı (derece)")
    g.add_argument("--grid", default="48x36", help="ısı haritası boyutu GxY (varsayılan 48x36)")
    g.add_argument("--range-db", type=float, default=4.0,
                   help="gösterim aralığı dB; 4 mikrofonda 4'ten büyük seçmeyin (hayalet loblar)")
    g.add_argument("--channels", default=None,
                   help="kanal eşlemesi, ör. '2,0,1,3': geometrideki i. mikrofon = kayıttaki kanal[i]. "
                        "Firmware sırası tutmuyorsa kullanın")


def load_geometry(args) -> np.ndarray:
    return geometry.from_json(args.geometry)


def select_channels(x: np.ndarray, args, n_mics: int) -> np.ndarray:
    """Kaydı geometrinin kanal sırasına getirir."""
    if args.channels:
        order = [int(c) for c in args.channels.split(",")]
        if len(order) != n_mics:
            raise SystemExit(f"--channels {n_mics} kanal içermeli, {len(order)} verildi")
        x = x[order]
    if x.shape[0] != n_mics:
        raise SystemExit(f"Kayıtta {x.shape[0]} kanal var, geometride {n_mics} mikrofon. "
                         "--channels ile hangi kanalların kullanılacağını seçin.")
    return x


def make_beamformer(args, fs: int, mic_pos: np.ndarray) -> Beamformer:
    w, h = (int(v) for v in args.grid.lower().split("x"))
    cfg = BeamformerConfig(
        mic_pos=mic_pos, fs=fs, nfft=args.nfft, f_lo=args.f_lo, f_hi=min(args.f_hi, fs / 2 - 1),
        weighting="none" if args.weighting != "phat" else "phat",
        focus_distance=args.focus,
        grid=GridConfig(hfov_deg=args.hfov, vfov_deg=args.vfov, width=w, height=h))
    cls = StftPhatBeamformer if args.weighting == "stft-phat" else Beamformer
    return cls(cfg)


def heat_message(bf: Beamformer, heat: np.ndarray, range_db: float, **extra) -> dict:
    """Panelin beklediği JSON (web/README.md): {t, w, h, data}. Ek alanları panel yok sayar."""
    disp = to_display(heat, range_db)
    pk = bf.peak(heat)
    h, w = disp.shape
    msg = {"t": time.time(), "w": int(w), "h": int(h),
           "data": [round(float(v), 3) for v in disp.ravel()],
           "az": round(pk["az_deg"], 2), "el": round(pk["el_deg"], 2)}
    msg.update(extra)
    return msg


def iter_frames(x: np.ndarray, frame_len: int, hop: int):
    """[M, N] kaydı kareler halinde verir: (başlangıç örneği, [M, frame_len])."""
    for start in range(0, x.shape[1] - frame_len + 1, hop):
        yield start, x[:, start:start + frame_len]
