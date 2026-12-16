"""Gerçek donanımda ilk kontroller: kanal sağlığı, kanal sırası (dokunma testi) ve senkron (GCC-PHAT).

1) Kanal sağlığı + senkron: kaynağı bilinen bir yöne koyun (en kolayı tam karşı: az 0, el 0),
   3–10 kHz gürültü çalın, birkaç saniye kaydedin:
       python dsp/sync_check.py kayit_on.wav --az 0 --el 0
       python dsp/sync_check.py kayit_sag.wav --az 60      # yandan: gecikmeler büyür, işaret doğru mu?
   Her mikrofon çifti için ölçülen gecikme beklenenle karşılaştırılır. Fark 0,5 örnekten büyükse
   ya kanal sırası yanlış ya da kanallar arasında örnek kayması (senkron hatası) var.

2) Dokunma testi (kanal sırası): kayıt sürerken mikrofonlara geometri sırasıyla (JSON'daki mics_m sırası;
   tri8: merkez, üst, sol-alt, sağ-alt) birer kez parmakla hafifçe vurun:
       python dsp/sync_check.py kayit_dokunma.wav --tap
   Çıktı, hangi vuruşun hangi kanalda en güçlü olduğunu ve önerilen --channels eşlemesini verir.
"""
from __future__ import annotations

import argparse
from itertools import combinations

import numpy as np

import common
from acam import direction
from acam.beamformer import C_SOUND


def mic_names(pos: np.ndarray) -> list[str]:
    names = []
    for i, (x, y, _) in enumerate(pos):
        if np.hypot(x, y) < 0.01:
            d = "merkez"
        else:
            v = "üst" if y > 0.02 else "alt" if y < -0.02 else ""
            h = "sağ" if x > 0.02 else "sol" if x < -0.02 else ""
            d = "-".join(s for s in (h, v) if s) or "?"
        names.append(f"m{i} {d}")
    return names


def channel_health(x: np.ndarray, names: list[str]) -> None:
    print("Kanal sağlığı")
    rms_db = 20 * np.log10(np.sqrt(np.mean((x - x.mean(1, keepdims=True)) ** 2, axis=1)) + 1e-12)
    ref = np.median(rms_db)
    for i, n in enumerate(names):
        flags = []
        if rms_db[i] < -90:
            flags.append("SESSİZ/ölü kanal")
        elif abs(rms_db[i] - ref) > 6:
            flags.append(f"seviye diğerlerinden {rms_db[i] - ref:+.0f} dB farklı")
        if np.abs(x[i]).max() > 0.99:
            flags.append("kırpılma")
        if abs(x[i].mean()) > 0.05:
            flags.append(f"DC kayması {x[i].mean():+.2f}")
        print(f"  kanal {i} ({n:12}) RMS {rms_db[i]:6.1f} dBFS  {'; '.join(flags) or 'ok'}")
    print()


def gcc_lags(x: np.ndarray, fs: int, f_lo: float, f_hi: float, max_lag: float, nfft: int = 4096, up: int = 16):
    """Her çift için GCC-PHAT gecikmesi (örnek, alt-örnek). lag_ij > 0: i, j'den sonra duyuyor."""
    M, N = x.shape
    nfft = min(nfft, 1 << int(np.floor(np.log2(N))))
    hop = nfft // 2
    idx = np.arange(nfft)[None, :] + hop * np.arange(1 + (N - nfft) // hop)[:, None]
    X = np.fft.rfft(x[:, idx] * np.hanning(nfft), axis=-1)            # [M, B, F]
    f = np.fft.rfftfreq(nfft, 1 / fs)
    band = (f >= f_lo) & (f <= f_hi)
    L = int(np.ceil((max_lag + 3) * up))
    out = {}
    for i, j in combinations(range(M), 2):
        G = np.mean(X[i] * X[j].conj(), axis=0)
        G = np.where(band, G / (np.abs(G) + 1e-12), 0)
        r = np.fft.irfft(G, nfft * up)
        r = np.concatenate([r[-L:], r[:L + 1]])
        k = int(np.argmax(r))
        out[(i, j)] = ((k - L) / up, float(r[k] / (band.sum() / (nfft / 2 + 1) + 1e-12)))
    return out


def sync_report(x, fs, pos, names, args) -> None:
    d = np.linalg.norm(pos[:, None] - pos[None], axis=-1)
    lags = gcc_lags(x, fs, args.f_lo, args.f_hi, max_lag=d.max() / C_SOUND * fs)
    exp = None
    if args.az is not None:
        u = direction(args.az, args.el)
        if args.dist:                     # yakın alan: kaynağa gerçek mesafeler
            tau = np.linalg.norm(args.dist * u - pos, axis=1) / C_SOUND
        else:                             # acam ile aynı uzak alan modeli
            tau = -(pos @ u) / C_SOUND
        exp = {k: (tau[k[0]] - tau[k[1]]) * fs for k in lags}
    print(f"Senkron / gecikme (GCC-PHAT, {args.f_lo:.0f}–{args.f_hi:.0f} Hz, 1 örnek = {1e6 / fs:.1f} µs)"
          + (f", beklenen kaynak az {args.az:+.0f}° el {args.el:+.0f}°" if exp else ""))
    print(f"  {'çift':28} {'ölçülen':>9} {'fiziksel sınır':>14} {'beklenen':>9} {'fark':>7}  durum")
    bad = 0
    for (i, j), (lag, _) in lags.items():
        lim = d[i, j] / C_SOUND * fs
        status = []
        if abs(lag) > lim + 0.5:
            status.append("İMKÂNSIZ gecikme: senkron hatası")
        e = exp[(i, j)] if exp else None
        if e is not None and abs(lag - e) > 0.5:
            status.append("beklenenden farklı")
        bad += bool(status)
        es = f"{e:+8.2f}" if e is not None else "       —"
        ds = f"{lag - e:+6.2f}" if e is not None else "     —"
        print(f"  {names[i] + ' – ' + names[j]:28} {lag:+8.2f}  {'±' + format(lim, '.2f'):>13} {es} {ds}  "
              f"{'; '.join(status) or 'ok'}")
    print()
    if exp is None:
        print("Beklenen yön verilmedi (--az/--el): yalnızca fiziksel sınır kontrol edildi.")
    elif bad == 0:
        print("Tüm çiftler beklenenle 0,5 örnek içinde: kanal sırası ve senkron doğru görünüyor.")
    else:
        print("Sorunlu çiftler var. Bir kanal tüm çiftlerinde aynı miktarda kayıksa o kanalda örnek kayması "
              "vardır (firmware/DMA). Desen dağınıksa önce kanal sırasını --tap ile kontrol edin. "
              "Kaynağın gerçekten söylenen yönde olduğundan da emin olun.")


def tap_report(x, fs, names) -> None:
    win = int(0.05 * fs)
    n = x.shape[1] // win
    e = 10 * np.log10(np.mean(x[:, :n * win].reshape(x.shape[0], n, win) ** 2, axis=2) + 1e-20)   # [M, n]
    floor = np.median(e, axis=1, keepdims=True)
    rel = e - floor
    taps, last = [], -10
    for k in range(n):
        top = int(np.argmax(rel[:, k]))
        srt = np.sort(rel[:, k])
        if rel[top, k] > 15 and srt[-1] - srt[-2] > 4 and k - last > 4:   # belirgin ve tek kanalda baskın
            taps.append((k * win / fs, top, srt[-1] - srt[-2]))
            last = k
    print("Dokunma testi: vuruşlar (vuruş sırası = geometri sırası olmalı)")
    if not taps:
        print("  Belirgin vuruş bulunamadı. Daha sert vurun ya da vuruşlar arasında 0,5 s bekleyin.")
        return
    for t, ch, margin in taps:
        print(f"  {t:6.2f} s  en güçlü kanal {ch}  (ikinciden {margin:.0f} dB önde)")
    seq = [ch for _, ch, _ in taps]
    M = x.shape[0]
    if len(seq) == M and sorted(seq) == list(range(M)):
        if seq == list(range(M)):
            print("\nKanal sırası geometriyle aynı. --channels gerekmez.")
        else:
            print("\nKanal sırası farklı. " + ", ".join(f"{names[i]} -> kanal {c}" for i, c in enumerate(seq)))
            print(f"Kullanın: --channels {','.join(map(str, seq))}   (ya da firmware'de sırayı düzeltin)")
    else:
        print(f"\n{M} ayrı kanalda birer vuruş bekleniyordu, bulunan sıra: {seq}. Testi tekrarlayın.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("wav")
    p.add_argument("--tap", action="store_true", help="dokunma testi modu")
    p.add_argument("--az", type=float, default=None, help="kaynağın bilinen azimutu (sağ +)")
    p.add_argument("--el", type=float, default=0.0, help="kaynağın bilinen yükselişi (yukarı +)")
    p.add_argument("--dist", type=float, default=None,
                   help="kaynak mesafesi (m); verilirse beklenen gecikme yakın alana göre hesaplanır")
    p.add_argument("--geometry", default=str(common.DEFAULT_GEOMETRY))
    p.add_argument("--channels", default=None, help="kanal eşlemesi (bkz. offline.py)")
    p.add_argument("--f-lo", type=float, default=3000.0)
    p.add_argument("--f-hi", type=float, default=10000.0)
    args = p.parse_args()

    pos = common.geometry.from_json(args.geometry)
    x, fs = common.read_wav(args.wav)
    names = mic_names(pos)
    print(f"{args.wav}: {x.shape[0]} kanal, {fs} Hz, {x.shape[1] / fs:.1f} s; geometri {pos.shape[0]} mik\n")
    if args.tap:
        if x.shape[0] != pos.shape[0]:
            print(f"Uyarı: kayıtta {x.shape[0]} kanal, geometride {pos.shape[0]} mikrofon\n")
        tap_report(x, fs, names)
        return
    x = common.select_channels(x, args, pos.shape[0])
    channel_health(x, names)
    sync_report(x, fs, pos, names, args)


if __name__ == "__main__":
    main()
