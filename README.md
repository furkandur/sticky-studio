# Sticky Studio

Pinterest panolarından veya yerel görsellerden **cm ölçekli, kesime hazır sticker sayfaları** oluşturan modern, 3 adımlı web uygulaması.

## Özellikler
- **Adım 1 — Görselleri Topla:** Herkese açık Pinterest panolarındaki tüm orijinal (`/originals/`) pinleri (alt bölümler dahil) çeker veya sürükle-bırak ile yerel görsel yükler. Çoklu sticker sayfalarını otomatik algılar ve her görsel için **Parçalara Ayır / Tekil / Tam Sayfa / ✨ AI Ayır** rolü seçtirir.
- **Adım 2 — Birleşik Sticker Atölyesi:**
  - Çoklu sayfa ayırma (düz, beyaz konturlu, puantiyeli/desenli arka planlar dahil) ve arka plan temizlemeyi tek geçişte tamamlar.
  - **Kategoriye Göre** (`Unique` / `Dörtgen` / `Tam Sayfa` / `Hariç`) veya **Sayfaya Göre Gruplu** görünüm.
  - **İnteraktif Sticker Düzenleyici:** Canlı sliderlar (tolerans, kenar genişlet/daralt, küçük detay eşiği, kırpma alanı), **✨ Yerel AI kesim (`u2netp`, 0 token)**, **Sihirli Değnek** (bölgesel veya global renk silme) ve **Geri Getir / Sil Fırçası**.
  - **Manuel Kutuyla Kesme:** Herhangi bir sayfada dikdörtgen çizerek yeni sticker ekleme.
- **Adım 3 — Baskı Sayfaları:** `Unique`, `Dörtgen` ve `Tam Sayfa` için ayrı `cm` ölçeği, A4/A5/A3/Letter/özel kağıt boyutu, 150/300 DPI, şeffaf PNG veya beyaz arka plan, beyaz kontur, kesim çizgisi ve **PNG / ZIP / PDF** çıktısı.
- **Modern & Mobil Uyumlu Arayüz:** Sistem temasını takip eden tek ikonlu açık/koyu tema geçişi ve tam responsive tasarım.

## Yerel Kurulum

```bash
pip install -r requirements.txt
python webapp/app.py
```

Tarayıcıda `http://127.0.0.1:8080` adresini açın.

## Buluta Yayınlama (Deploy)

### Railway / Docker
Repo kök dizininde `u2netp.onnx` yerel AI modelini derleme sırasında indiren [Dockerfile](./Dockerfile) hazırdır:
- [Railway](https://railway.app/new) üzerinden GitHub reposunu bağlayarak doğrudan yayınlayabilirsiniz.
- Docker ile yerel/sunucuda çalıştırma:
  ```bash
  docker build -t sticky-studio .
  docker run -p 8080:8080 sticky-studio
  ```

### Render (Blueprint)
[render.yaml](./render.yaml) üzerinden [Render Blueprints](https://dashboard.render.com/blueprints) ile tek tıkla dağıtabilirsiniz.
