"""Bilinen yönde bir kaynakla sahte çok kanallı WAV üretir (kartsız uçtan uca test için).

Örnekler:
    python dsp/simulate_wav.py sim_30.wav --az 30 --el 0
    python dsp/simulate_wav.py sim_sweep.wav --sweep 25 --seconds 8        # kaynak -25°..+25° gezer
    python dsp/simulate_wav.py sim_kayik.wav --az 0 --sync-offset 0,0,1,1  # 2. I2S hattı 1 örnek geç
    python dsp/simulate_wav.py sim_oda.wav --az 20 --room                  # yankılı oda (pyroomacoustics)
"""
from __future__ import annotations

import argparse

import numpy as np

import common  # noqa: F401  (acam yolunu ayarlar)
from acam import direction, geometry
from acam.sim import Impairments, band_noise, simulate_free_field


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("out", help="yazılacak WAV")
    p.add_argument("--geometry", default=str(common.DEFAULT_GEOMETRY))
    p.add_argument("--fs", type=int, default=48000)
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--az", type=float, default=0.0, help="azimut, sağ + (derece)")
    p.add_argument("--el", type=float, default=0.0, help="yükseliş, yukarı + (derece)")
    p.add_argument("--dist", type=float, default=1.5, help="kaynak mesafesi (m)")
    p.add_argument("--sweep", type=float, default=None, help="kaynak -S..+S derece arasında yatay gezer")
    p.add_argument("--band", default="3000,10000", help="kaynak gürültü bandı Hz")
    p.add_argument("--snr", type=float, default=20.0)
    p.add_argument("--sync-offset", default=None, help="kanal başına örnek kayması, ör. 0,0,1,1")
    p.add_argument("--room", action="store_true", help="yankılı oda (RT60 0,4 s; pyroomacoustics gerekir)")
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()

    pos = geometry.from_json(a.geometry)
    rng = np.random.default_rng(a.seed)
    lo, hi = (float(v) for v in a.band.split(","))
    n = int(a.seconds * a.fs)
    imp = Impairments(snr_db=a.snr,
                      sync_offset_samples=[int(v) for v in a.sync_offset.split(",")] if a.sync_offset else None)

    seg = int(0.1 * a.fs) if a.sweep is not None else n
    out = []
    for i, start in enumerate(range(0, n, seg)):
        m = min(seg, n - start)
        az = a.az if a.sweep is None else -a.sweep + 2 * a.sweep * start / max(1, n - seg)
        src = a.dist * direction(az, a.el)
        s = band_noise(m, a.fs, lo, hi, rng)
        if a.room:
            from acam.sim import simulate_room
            out.append(simulate_room(s, src, pos, a.fs, imp=imp, rng=rng))
        else:
            out.append(simulate_free_field(s, src, pos, a.fs, imp, rng=rng))
    x = np.concatenate(out, axis=1)
    common.write_wav(a.out, x, a.fs)
    what = f"az {-a.sweep:+.0f}°..{a.sweep:+.0f}°" if a.sweep is not None else f"az {a.az:+.1f}°, el {a.el:+.1f}°"
    print(f"{a.out}: {x.shape[0]} kanal, {a.fs} Hz, {a.seconds} s, kaynak {what}, {a.dist} m")


if __name__ == "__main__":
    main()
