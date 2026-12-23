# TrCraft

Oyunları Türkçeye çeviren Windows uygulaması. Oyunu seçersin; TrCraft metin dosyalarını bulur, orijinallerini
yedekler, çevirir ve oyuna ekler. **Orijinale Döndür** düğmesi her şeyi eski haline getirir.

## Kullanım

1. [TrCraft.zip](https://github.com/dondurmaci63/TrCraft/releases/latest/download/TrCraft.zip) dosyasını indir, bir klasöre çıkar (**Tümünü ayıkla**) ve içindeki `TrCraft.exe` dosyasını aç; yanındaki `_internal` klasörü onunla kalmalı. Steam, Epic ve GOG oyunların solda listelenir; listede olmayan için **Oyun klasörü ekle**.
2. Daha iyi çeviri için **Ayarlar**'a DeepL API anahtarını gir. Boş bırakırsan Google Çeviri kullanılır.
3. Oyunu seç, **Türkçe Yap**'a bas. Oyunun dili İngilizce kalmalı, Türkçe onun yerine geçer.
4. Yeni sürüm çıkınca soldaki **Güncelle** düğmesi kırmızı olur; bas, gerisini TrCraft yapar.

Yedekler ve ayarlar `%LOCALAPPDATA%\TrCraft` klasöründedir. Oyun metinleri çeviri için seçilen servise gönderilir.

## Desteklenenler

| Tür | Not |
| --- | --- |
| Unity | Bazı oyunlar değişen dosyayı reddedebilir |
| Unreal Engine | Şifreli, imzalı ve Oodle ile sıkıştırılmış paketler hariç |
| GameMaker (`data.win`) | Eksik Türkçe harfler yazı tipine eklenir. YYC ile derlenmiş oyunlar hariç |
| Ren'Py, RPG Maker MV/MZ ve açık metin dosyaları | JSON, XML, CSV, INI, PO, SRT… |

Godot ve RPG Maker VX Ace henüz desteklenmiyor.

## Geliştirme

Python 3.12 gerekir.

```
pip install -r requirements.txt pytest
python -m trcraft
python -m pytest
```

Her gönderimde GitHub Actions testleri Windows'ta çalıştırır ve `TrCraft` paketini üretir. `trcraft/__init__.py` içindeki
sürüm numarası artmışsa paketi Releases'te yayınlar.
