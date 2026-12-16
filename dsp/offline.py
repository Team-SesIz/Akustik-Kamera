"""Kayıttan (WAV) ısı haritası ve yön tahmini; doğruluk tablosu.

Tek dosya:
    python dsp/offline.py kayit.wav
    python dsp/offline.py kayit.wav --expect-az 30 --expect-el 0 --png kayit.png

Kayıt seti (buluşmadaki ölçümler) — manifest CSV, başlık satırı: file,az,el[,dist]
    python dsp/offline.py --manifest olcumler.csv --csv sonuc.csv
Manifestteki dosya yolları manifestin bulunduğu klasöre göredir.

Not: Beklenen açılar dizinin merkezine göre ölçülür; x sağ, y yukarı. Azimut sağa +, yükseliş yukarı +.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np

import common
from acam import angle_between_deg, direction


def analyze(path: Path, args, mic_pos: np.ndarray, expect=None) -> dict:
    x, fs = common.read_wav(path)
    x = common.select_channels(x, args, mic_pos.shape[0])
    bf = common.make_beamformer(args, fs, mic_pos)
    frame_len = int(args.frame_ms * fs / 1000)
    if frame_len < args.nfft:
        raise SystemExit(f"--frame-ms çok kısa: en az {1000 * args.nfft / fs:.0f} ms")
    az, el, heats = [], [], []
    for _, fr in common.iter_frames(x, frame_len, frame_len):
        if np.std(fr) < 1e-7:      # sessiz/boş kare
            continue
        h = bf.process(fr)
        pk = bf.peak(h)
        az.append(pk["az_deg"]); el.append(pk["el_deg"]); heats.append(h)
    if not heats:
        raise SystemExit(f"{path}: işlenecek kare yok (kayıt çok kısa ya da sessiz)")
    az, el = np.array(az), np.array(el)
    res = {"file": str(path), "fs": fs, "frames": len(az),
           "az_med": float(np.median(az)), "el_med": float(np.median(el)),
           "az_iqr": float(np.subtract(*np.percentile(az, [75, 25]))),
           "el_iqr": float(np.subtract(*np.percentile(el, [75, 25])))}
    if expect is not None:
        u = direction(*expect)
        errs = np.array([angle_between_deg(direction(a, e), u) for a, e in zip(az, el)])
        res.update(exp_az=expect[0], exp_el=expect[1],
                   err_med=float(np.median(errs)), err_p90=float(np.percentile(errs, 90)))
    res["_mean_heat"] = np.mean(heats, axis=0)
    res["_bf"] = bf
    return res


def save_png(res: dict, out: Path, range_db: float) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib yok, PNG atlandı")
        return
    bf = res["_bf"]
    g = bf.cfg.grid
    disp = common.to_display(res["_mean_heat"], range_db)
    ext = [-g.hfov_deg / 2, g.hfov_deg / 2, -g.vfov_deg / 2, g.vfov_deg / 2]
    fig, ax = plt.subplots(figsize=(6, 4.5))
    ax.imshow(disp, extent=ext, cmap="inferno", vmin=0, vmax=1, aspect="auto")
    ax.plot(res["az_med"], res["el_med"], "c+", ms=14, mew=2, label="tahmin (medyan)")
    if "exp_az" in res:
        ax.plot(res["exp_az"], res["exp_el"], "wo", mfc="none", ms=14, mew=2, label="beklenen")
    ax.set_xlabel("görüntü yatay (≈ azimut, °)"); ax.set_ylabel("görüntü dikey (≈ yükseliş, °)")
    ax.set_title(Path(res["file"]).name, fontsize=10)
    ax.legend(loc="lower right", fontsize=8)
    fig.tight_layout(); fig.savefig(out, dpi=120); plt.close(fig)
    print(f"  PNG: {out}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("wav", nargs="?", help="tek kayıt")
    p.add_argument("--manifest", help="CSV: file,az,el[,dist]")
    p.add_argument("--expect-az", type=float)
    p.add_argument("--expect-el", type=float, default=0.0)
    p.add_argument("--frame-ms", type=float, default=100.0, help="kare uzunluğu (varsayılan 100 ms)")
    p.add_argument("--png", help="ortalama ısı haritasını PNG olarak kaydet (tek dosya modu)")
    p.add_argument("--png-dir", help="manifest modunda her kayıt için PNG klasörü")
    p.add_argument("--csv", help="sonuç tablosunu CSV olarak yaz")
    common.add_beamformer_args(p)
    args = p.parse_args()
    mic_pos = common.load_geometry(args)

    jobs = []
    if args.manifest:
        base = Path(args.manifest).resolve().parent
        with open(args.manifest, newline="") as f:
            for row in csv.DictReader(f):
                jobs.append((base / row["file"].strip(), (float(row["az"]), float(row.get("el") or 0)),
                             row.get("dist", "")))
    elif args.wav:
        exp = (args.expect_az, args.expect_el) if args.expect_az is not None else None
        jobs.append((Path(args.wav), exp, ""))
    else:
        p.error("bir WAV ya da --manifest verin")

    print(f"geometri: {Path(args.geometry).name}, bant {args.f_lo:.0f}–{args.f_hi:.0f} Hz, "
          f"ağırlık {args.weighting}, FOV {args.hfov:.0f}°x{args.vfov:.0f}°\n")
    hdr = f"{'kayıt':28} {'kare':>4} {'az med':>7} {'el med':>7} {'az IQR':>6} {'beklenen':>13} {'hata med':>8} {'p90':>6}"
    print(hdr); print("-" * len(hdr))
    rows = []
    for path, exp, dist in jobs:
        r = analyze(path, args, mic_pos, exp)
        e = f"{r['exp_az']:+6.1f},{r['exp_el']:+5.1f}" if "exp_az" in r else "—"
        em = f"{r['err_med']:7.1f}°" if "err_med" in r else "—"
        ep = f"{r['err_p90']:5.1f}°" if "err_p90" in r else "—"
        print(f"{Path(r['file']).name[:28]:28} {r['frames']:4d} {r['az_med']:+6.1f}° {r['el_med']:+6.1f}° "
              f"{r['az_iqr']:5.1f}° {e:>13} {em:>8} {ep:>6}")
        if args.png and len(jobs) == 1:
            save_png(r, Path(args.png), args.range_db)
        if args.png_dir:
            Path(args.png_dir).mkdir(parents=True, exist_ok=True)
            save_png(r, Path(args.png_dir) / (path.stem + ".png"), args.range_db)
        r["dist"] = dist
        rows.append({k: v for k, v in r.items() if not k.startswith("_")})

    errs = [r["err_med"] for r in rows if "err_med" in r]
    if len(errs) > 1:
        print(f"\nTüm kayıtlar: hata medyanı {np.median(errs):.1f}°, en kötü {max(errs):.1f}° "
              f"(hedef: 10°'nin altı)")
    if args.csv:
        keys = ["file", "dist", "exp_az", "exp_el", "az_med", "el_med", "az_iqr", "el_iqr",
                "err_med", "err_p90", "frames", "fs"]
        with open(args.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            w.writeheader(); w.writerows(rows)
        print(f"CSV: {args.csv}")


if __name__ == "__main__":
    main()
