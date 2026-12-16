# dsp/ — beamforming ile web paneli arasındaki köprü

Algoritmanın kendisi `acam` paketinde ([Team-SesIz/microphone-simulations](https://github.com/Team-SesIz/microphone-simulations)).
Bu klasör onu gerçek kayıtlara, karta ve web paneline bağlar. `acam` şu sırayla aranır: `ACAM_PATH` ortam değişkeni,
bu reponun içindeki `microphone-simulations/`, reponun yanındaki `../microphone-simulations/`.

```bash
pip install numpy websockets          # matplotlib isteğe bağlı (offline.py --png)
```

| Dosya | Ne yapar |
|---|---|
| `ws_server.py` | Sesi alır, ısı haritasını hesaplar, panele WebSocket'ten gönderir. `web/fake_server.py`'nin gerçek karşılığı |
| `offline.py` | WAV kaydından yön tahmini ve doğruluk tablosu (CSV, PNG) |
| `sync_check.py` | Donanımdaki ilk kontroller: kanal sağlığı, dokunma testiyle kanal sırası, GCC-PHAT ile senkron |
| `simulate_wav.py` | Bilinen yönde sahte kayıt üretir; kartsız uçtan uca test için |
| `common.py` | WAV okuma/yazma, beamformer kurulumu, ortak ayarlar |

Varsayılanlar: 4 mikrofonlu `tri8_perfboard` dizisi, 3–10 kHz bant, PHAT, 48×36 ızgara, 60°×45° görüş açısı,
4 dB gösterim aralığı. Hepsi komut satırından değişir (`--help`).

## Kartsız uçtan uca deneme

```bash
python dsp/simulate_wav.py /tmp/sweep.wav --sweep 25 --seconds 8
python dsp/ws_server.py --wav /tmp/sweep.wav          # ya da: python dsp/ws_server.py --sim
python -m http.server 8000                             # ayrı terminalde, repo kökünde
# (panelin güncel hâli kökteki index.html; web/ altındaki eski sürüm)
```

Panelde: Veri kaynağı → WebSocket → `ws://localhost:8765` → Bağlan. **"Eşik" ayarını 0 yapın**, çünkü `to_display` zaten
tepeden 4 dB aşağısını kesiyor.

## Gerçek donanımda kontrol sırası

1. **Kanal sırası.** Kayıt alırken mikrofonlara geometri sırasıyla (merkez, üst, sol-alt, sağ-alt) birer kez vurun:
   `python dsp/sync_check.py dokunma.wav --tap`. Sıra farklıysa çıktıdaki `--channels` değerini bütün betiklerde kullanın
   ya da firmware'de düzeltin.
2. **Senkron.** Kaynağı tam karşıya koyun, 3–10 kHz gürültü çalın:
   `python dsp/sync_check.py on.wav --az 0 --dist 1.5`. Bir de yandan deneyin (`--az 60`).
   Fark 0,5 örneği aşıyorsa kanal kayması var. Bir örneklik kayma bile yaklaşık 3,5° hata demek.
3. **Kamera görüş açısı.** 1 m uzaktaki bir duvarda görüntünün kapladığı genişlik `w` metre ise
   `hfov = 2·atan(w/2)`. Değeri `--hfov/--vfov` ile verin. Yanlış verilirse harita görüntüyle hizalanmaz.
4. **Doğruluk testi.** Kayıtları ve konumlarını `olcumler.csv` dosyasına yazın (`file,az,el,dist`):
   `python dsp/offline.py --manifest olcumler.csv --csv sonuc.csv --png-dir png/`
5. **Canlıya geçiş.** Yöntem veri hattı kararına bağlı:
   - Parça parça yakalama: Linux tarafı her yakalamayı bir klasöre WAV olarak yazar, `ws_server.py --watch klasör` bunları
     işler. Dosyayı önce başka bir adla yazıp sonra yeniden adlandırın ya da sunucunun boyut kararlılığı kontrolüne güvenin.
   - Ham akış (USB ses kartı, SPI gibi): `... | python dsp/ws_server.py --stdin --in-channels 4 --fs 48000`
     (aralıklı int16 bekler).
   - STM32'de CSM hesaplanırsa: alınan matrisi `Beamformer.from_csm(R)`'ye verin. `R`'nin biçimi `[F, M, M]` complex.
     Bunun için henüz bir giriş yok, format `docs/interfaces.md`'de netleşince eklenecek.

## Koordinatlar ve işaretler

x sağ, y yukarı, z kameranın baktığı yön. Azimut sağa doğru pozitif, yükseliş yukarı doğru pozitif. Isı haritasında
satır 0 görüntünün üstü. Kaynak sağdayken harita solda çıkıyorsa kanal sırası ya da kamera aynalaması yanlıştır.

## Bilinen sınırlar

- Doğrulama yalnızca simülasyonla yapıldı (yankısız ortam, `simulate_wav.py`). İlk gerçek kayıtlar ilk gerçek test olacak.
- `--weighting stft-phat` deneme amaçlı. `acam`'ın test edilmiş varsayılanı `phat`.
- `ws_server.py` panel bağlantılarında kimlik doğrulaması yapmaz. Sadece güvendiğiniz bir ağda çalıştırın.
