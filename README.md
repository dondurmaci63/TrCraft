# TrCraft

Oyunları Türkçeye çeviren Windows uygulaması. Oyunu seçersin; TrCraft metin dosyalarını bulur, orijinallerini
yedekler, çevirir ve oyuna ekler. **Orijinale Döndür** düğmesi her şeyi eski haline getirir.

## Kullanım

1. [TrCraft.zip](https://github.com/dondurmaci63/TrCraft/releases/latest/download/TrCraft.zip) dosyasını indir, bir klasöre çıkar (**Tümünü ayıkla**) ve içindeki `TrCraft.exe` dosyasını aç; yanındaki `_internal` klasörü onunla kalmalı. Steam, Epic Games, GOG, Amazon Games, EA, Ubisoft ve Xbox oyunların solda kendiliğinden listelenir, mağazasız kurduklarını da arar. Uygulama açıkken yeni oyun kurarsan **Oyunları Tara**; yine çıkmayan için **Oyun klasörü ekle**.
2. **Ayarlar**'dan çeviriyi kimin yapacağını seç: **DeepL** (en doğal Türkçe, ücretsiz anahtar ister), **Google** (anahtarsız; DeepL anahtarını da yazarsan Google takılınca kalanları DeepL çevirir) ya da **Yerel** (modeli bir kez iner, sonra internetsiz çalışır).
3. Oyunu seç, **Türkçe Yap**'a bas. Oyunun dili İngilizce kalmalı, Türkçe onun yerine geçer.
4. Beğenmediğin bir çeviri olursa **Çevirileri düzelt**'e bas, Türkçesini değiştir ve **Oyuna uygula** de.
5. Yeni sürüm çıkınca soldaki **Güncelle** düğmesi kırmızı olur; bas, gerisini TrCraft yapar.

Yedekler ve ayarlar `%LOCALAPPDATA%\TrCraft` klasöründedir. DeepL ya da Google seçiliyse oyun metinleri çeviri için o servise
gönderilir; Yerel seçiliyken hiçbir metin bilgisayarından çıkmaz.

## Çevrim içi oyunlar ve antivirüs

- Oyunda hile koruması (Easy Anti-Cheat, BattlEye, VAC…) bulursa TrCraft uyarır. Dosyaları değişmiş bir oyunla çevrim içi
  oynamak **hesabının banlanmasına** yol açabilir. TrCraft hiçbir korumayı atlatmaz; karar senin. Çevrim içi oynamadan önce
  **Orijinale Döndür**. Uyarı çıkmaması oyunun kesinlikle güvenli olduğu anlamına gelmez.
- TrCraft yönetici izni istemez, betik çalıştırmaz ve başka programlara dokunmaz. Her sürüm Windows Defender ile taranır.
  Uygulama henüz dijital imzalı olmadığı için Windows ilk açılışta yine de uyarı gösterebilir.

## Desteklenenler

| Tür | Not |
| --- | --- |
| Unity | Bazı oyunlar değişen dosyayı reddedebilir |
| Unreal Engine | Şifreli, imzalı ve Oodle ile sıkıştırılmış paketler hariç |
| GameMaker (`data.win`) | YYC ile derlenmiş oyunlar hariç |
| Ren'Py, RPG Maker MV/MZ ve açık metin dosyaları | JSON, XML, CSV, INI, PO, SRT… |

Oyunun yazı tipinde ğ, ı, ş gibi harfler yoksa TrCraft onları yazı tipine ekler (TTF, OTF, BMFont, GameMaker, Unity ve Ren'Py).
Ekleyemediği yerde benzer düz harfi yazar.

Godot ve RPG Maker VX Ace henüz desteklenmiyor. Microsoft Store'un kilitli `WindowsApps` klasöründeki oyunlar da
Türkçeleştirilemez: Windows oradaki dosyaların değişmesine izin vermez. Xbox uygulamasının `XboxGames` klasörüne kurdukları çalışır.

## Yerel çeviri modeli

TrCraft bilgisayarının belleğine (RAM) uygun modeli kendisi seçer ve bir kez indirir:

| Bellek | Model | İndirme |
| --- | --- | --- |
| 16 GB ve üstü | Gemma 4 12B | 7,5 GB |
| 12 GB | Gemma 4 E4B | 5,4 GB |
| 8 GB | Gemma 4 E2B | 3,5 GB |
| Daha az | quickmt-en-tr | 0,4 GB |

Büyük model daha doğal çevirir ama yavaştır; büyük oyunlar saatler sürebilir. Durdurursan çevrilenler saklanır.

- [Gemma 4](https://ai.google.dev/gemma), Google DeepMind, [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0).
- [quickmt/quickmt-en-tr](https://huggingface.co/quickmt/quickmt-en-tr), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Gemma'yı çalıştıran program: [llama.cpp](https://github.com/ggml-org/llama.cpp), MIT. Paketin içindedir ve yalnız bu bilgisayardan erişilir.

## Geliştirme

Python 3.12 gerekir.

```
pip install -r requirements.txt pytest
python tools/calistirici.py
python -m trcraft
python -m pytest
```

`calistirici.py` llama.cpp'yi getirir; o olmadan yalnız küçük yerel model çalışır.

Her gönderimde GitHub Actions testleri Windows'ta çalıştırır ve `TrCraft` paketini üretir. `trcraft/__init__.py` içindeki
sürüm numarası artmışsa paketi Releases'te yayınlar.
