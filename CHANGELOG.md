# Değişiklik Günlüğü (Changelog)

Bu proje [Keep a Changelog](https://keepachangelog.com/tr/1.1.0/) biçimini takip eder.

## [Unreleased]

## [1.2.0] — 2026-12-29
### İyileştirildi
- **İnce Uzuv ve Pastel Detay Koruması** ([`4f00f34`](https://github.com/furkandur/sticky-studio/commit/4f00f34)):
  - `flood_bg_mask` algoritmasına RGB renk gradyan bariyeri (`_rgb_grad_mag`) ve açık pastel renk koruması eklendi; ince ayak, kanat, kulak ve açık renkli kenarların arka plan silme sırasında erimesi engellendi.
  - Tekil sticker temizliğinde ana gövdeye yakın küçük detayları (ayak, kanat ucu, bıyık, küçük yıldız) koruyan `_recover_nearby_details` eklendi.
  - Çoklu sticker sayfası ayrımında aşındırma sertliği yumuşatıldı, beyaz arka plan eşiği sıkılaştırıldı (`lum >= 242, sat <= 16`) ve Voronoi güvenli geri bağlama ile komşu stickerları birleştirmeden ince uzuvların korunması sağlandı.

## [1.1.0] — 2026-12-29
### Eklendi
- **Sticker Bazında Canlı Slider İnce Ayar Penceresi** ([`512d2c7`](https://github.com/furkandur/sticky-studio/commit/512d2c7)):
  - Adım 3 (*Arka Planı Temizle*) ekranındaki her sticker kartına **`Ayar`** düğmesi ve canlı önizlemeli ince ayar penceresi (`#tune-modal`) eklendi.
  - `POST /api/tune-sticker` uç noktası ve `tune_piece_background` motoru ile 4 etkileşimli slider (**Arka Plan Toleransı**, **Kenar Genişlet / Daralt**, **Küçük Detay Eşiği**, **Kırpma Alanı Genişletme**), **İç boşlukları doldur**, **Arka planı silme (Ham)**, **Orijinali Gör / Sonucu Gör** karşılaştırması ve **Varsayılana Sıfırla** desteği getirildi.
  - Çoklu sayfadan bölünen her parça için orijinal yüksek çözünürlüklü kaynak koordinatı (`src_box`) saklanarak kenardan taşan uzuvların sonradan geri kazanılabilmesi sağlandı.
  - Kayıt sonrası yalnızca ilgili sticker kartının görseli yerinde güncellenerek kaydırma (scroll) konumu korundu.

## [1.0.0] — 2026-12-29
### Eklendi
- **Sticky Studio Web Uygulaması İlk Sürüm** ([`3d41b3c`](https://github.com/furkandur/sticky-studio/commit/3d41b3c)):
  - **Adım 1 — Pinleri Getir:** Herkese açık Pinterest pano bağlantılarından (alt bölümler dahil) tüm `/originals/` yüksek çözünürlüklü görselleri çekme ve sürükle-bırak ile yerel dosya yükleme.
  - **Adım 2 — Tam Sayfaları Seç & Şekilleri Ayır:** Çoklu sticker sayfalarını otomatik tespit edip ayıklanacak / **Tam Sayfa** kalacak sayfaları seçme; arka plan temizlemeden önce **Unique / Dörtgen / Tam Sayfa** olarak 3 kategoride kontrol etme (paralel işleme ve kaydırma konumu korumalı yerinde güncelleme).
  - **Adım 3 — Arka Planı Temizle:** Onaylanan kategoriye göre arka plan temizleme (`Unique` temizlenir, `Dörtgen` ve `Tam Sayfa` içi korunur).
  - **Adım 4 — Kağıda Yerleştir & İndir:** Her kategori için ayrı `cm` ölçeği, A4/A5/A3/Letter/özel kağıt boyutu, 150/300 DPI, şeffaf PNG veya beyaz arka plan, beyaz kontur, kesim çizgisi ve PNG / ZIP / PDF dışa aktarımı.
  - **Modern Responsive Arayüz:** Yeni kıvrık köşeli SVG logo ve sekme ikonu (`favicon.svg`), sistem temasını otomatik algılayan tek ikonlu açık/koyu tema geçişi ve tam mobil uyumluluk.
  - **Bulut Dağıtım Desteği:** `Dockerfile`, `Procfile`, `render.yaml`, `requirements.txt` ve `PORT`/`HOST` ortam değişkeni desteğiyle Railway ve Render uyumluluğu.
