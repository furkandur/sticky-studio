# Sticky Studio

Pinterest panolarından veya yerel görsellerden **cm ölçekli, kesime hazır sticker sayfaları** oluşturan sade ve modern web uygulaması.

## Özellikler
- **Pinterest Pano İçe Aktarma & Yerel Yükleme:** Herkese açık Pinterest panolarındaki tüm orijinal (`/originals/`) pinleri (alt bölümler dahil) çeker veya sürükle-bırak ile yerel görsel yükler.
- **Akıllı Çoklu Sayfa Ayırma & 3 Kategori:** Çoklu sticker sayfalarını otomatik tespit eder; hangilerinin parçalara ayrılacağını, hangilerinin **Tam Sayfa** kalacağını seçtirir ve arka plan silmeden önce **Unique / Dörtgen / Tam Sayfa** olarak sınıflandırır.
- **Kategoriye Özel Arka Plan Temizleme:** Unique şekillerin arka planını temizler, Dörtgen ve Tam Sayfa görsellerin içini korur.
- **cm Ölçekli Baskı Yerleşimi:** Her kategori için ayrı `cm` boyutu (oranı koruyarak), A4/A5/A3/Letter/özel kağıt boyutu, 150/300 DPI, şeffaf PNG veya beyaz arka plan, beyaz kontur ve kesim çizgisi ile **PNG / ZIP / PDF** çıktısı üretir.
- **Modern Arayüz:** Sistem temasını otomatik algılayan açık/koyu tema geçişi ve tam mobil uyumluluk.

## Yerel Kurulum

```bash
pip install -r requirements.txt
python webapp/app.py
```

Tarayıcıda `http://127.0.0.1:8080` adresini açın.

## Buluta Yayınlama (Deploy)

### Render (Ücretsiz Blueprint)
Bu repo kök dizininde `render.yaml` içerir:
1. [Render Dashboard → Blueprints](https://dashboard.render.com/blueprints) sayfasına gidin.
2. Bu GitHub reposunu bağlayın; servis otomatik olarak `render.yaml` üzerinden kurulup yayınlanır.

### Railway / Docker
Repo kök dizininde `Dockerfile` ve `Procfile` hazırdır:
- [Railway](https://railway.app/new) üzerinden GitHub reposunu seçerek doğrudan dağıtabilirsiniz.
- Veya Docker ile yerel/sunucuda çalıştırabilirsiniz:
  ```bash
  docker build -t sticky-studio .
  docker run -p 8080:8080 sticky-studio
  ```
