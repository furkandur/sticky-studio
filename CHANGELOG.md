# Değişiklik Günlüğü (Changelog)

Bu proje [Keep a Changelog](https://keepachangelog.com/tr/1.1.0/) biçimini takip eder.

## [Unreleased]

## [2.3.1] — 2026-12-31
### Düzeltildi
- **Railway (1 GB RAM / 0.5 vCPU) Kilitlenme ve Sonsuz Yükleme Ekranı Giderildi:**
  - Eski `/api/process` ucu 8 paralel iş parçacığıyla tüm yüksek çözünürlüklü NumPy dizilerini bellekte tuttuğu için bulut konteynerinde 1 GB RAM sınırını doldurup yanıt veremez hâle geliyordu.
  - Yeni **akışkan parçalı işleme** (`POST /api/process-init` + `POST /api/process-batch`) ile görseller 2'şerli partiler hâlinde işlenip her kaynak anında diske yazılıyor ve `gc.collect()` ile bellek boşaltılıyor (25 gerçek yüksek çözünürlüklü panoda sabit **~109 MB** aktif RAM, **~409 MB** tepe RAM).
  - Arayüzde yükleme ekranına canlı ilerleme sayacı (`Stickerlar hazırlanıyor… (6 / 37 görsel · 48 sticker)`) ve tüm API isteklerine `AbortController` zaman aşımı koruması eklendi.
  - `u2netp` ONNX çıkarımı tek kilit (`_AI_INFER_LOCK`) ve arena-kapalı modla sınırlandı; `Dockerfile` ortam değişkenlerine (`OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MALLOC_ARENA_MAX=2`, `STICKY_MAX_WORKERS=2`, `STICKY_MAX_SOURCE_SIDE=2200`) bulut konteyner korumaları eklendi.
  - Ön analiz (`detect_multi_sheet_info`) aşaması `im.draft` + `thumbnail(640)` kullanarak yüksek çözünürlüklü görsellerde RAM sıçramasını ~3× azalttı.

## [2.3.0] — 2026-12-31
### Eklendi
- **Sticker Bazında Özel Boyut İstisnaları (`cm`):**
  - Her sticker için isteğe bağlı özel `cm` uzunluğu ve eksen (**Genişlik / Yükseklik / Kategori Ekseni**) tanımlanabilir; boş bırakılan stickerlar kendi kategorisinin (`Unique` / `Dörtgen` / `Tam Sayfa`) varsayılan uzunluğunu kullanmaya devam eder.
  - **Adım 3 (*Baskı Sayfaları*)** sol paneline **Sticker Bazında Özel Boyut** düğmesi ve görsel toplu yönetim penceresi (`#size-modal` — kategori filtreleme, tekil/toplu temizleme, doğrudan *Uygula & Sayfaları Oluştur*) eklendi.
  - **Adım 2 (*Sticker Atölyesi*)** içindeki **Düzenle** penceresine de özel baskı boyutu alanı ve kart üzerinde mor istisna etiketi (ör. `G 4.5 cm`) eklendi.

## [2.2.0] — 2026-12-29
### İyileştirildi
- **2D MaxRects (BSSF) Sayfa Yerleşim Motoru:** Eski 1 boyutlu satır yerleşimi yerine 2 boyutlu `MaxRects` kutu yerleşim algoritması (`_MaxRectsBin`) eklendi.
  - **Tam Sayfa + Tekli Sticker Birlikte Sıkı Yerleşim:** Önce **Tam Sayfa** stickerlar (gerektiğinde 90° döndürülerek) mümkün olan en az sayfaya yerleştirilir; ardından her sayfadaki tüm yan ve alt boş cepler **Dörtgen** ve **Unique** tekli stickerlarla doldurulur.
  - Eski sayfalar tamamen dolmadan yeni sayfa açılmaz; kenar boşlukları ve sticker aralıkları çakışma olmadan korunur.

## [2.1.0] — 2026-12-29
### İyileştirildi
- **Hibrit Çoklu Sayfa Ayırma & Kesim Motoru (25 Gerçek Kawaii Panosu Üzerinde Doğrulandı):**
  - `2×2` döşemeli `u2netp` kesiminin stickerları ortadan dikey kesmesi ve beyaz çizim karakterlerinin yüzlerini silmesi giderildi; çoklu sayfalarda yapısal ayırma (beyaz kesim halkası + çok renkli puantiye/desen paleti + düz arka plan) önceliklendirilip `u2netp` AI yalnızca karmaşık/fotoğrafik tekil kesimler ve zorlu sayfa yedeği olarak konumlandırıldı.
  - **Tekil Beyaz Konturlu Sticker Algılayıcı (`_extract_single_white_diecut`):** Bulutlu, dokulu veya fotoğraf arka planı üstündeki tekil kesim stickerları (ör. pembe bulutlu kalp, domates fotoğrafı üstündeki domates stickerı) arka planı parçalamadan tek ve tertemiz parça olarak çıkarır.
  - **Bulanıklık, İnce Çizgi ve Boş Çerçeve Filtresi (`_is_valid_sticker_box`):** İnce kenar çizgileri, boş saydam çerçeveler ve bulanık yaprak/bulut/fotoğraf arka plan parçaları otomatik elenir.
  - **Tam Sayfa İllüstrasyon & Çerçeve Koruması:** Kenar çizgisi kırpmasında yalnızca gerçek ince çerçeveler kesilerek kenardaki stickerların tıraşlanması önlendi; tam kenarlı poster/illüstrasyonların gereksiz yere şeritlere bölünmesi engellendi.
  - İşlem süresi 25 gerçek yüksek çözünürlüklü Pinterest görselinde **43.2 sn → 24.3 sn**'ye düşürüldü.

## [2.0.1] — 2026-12-29
### Değiştirildi
- **Varsayılan AI Ayırma ve Kesim:** Çoklu sayfa ayırma (`2×2` parçalı `u2netp` AI + yoğun sayfa akıllı geri dönüşü), tekil sticker temizliği, manuel kutu kesimi ve sticker düzenleyici varsayılan olarak yerel AI (`u2netp`, 0 token) kullanacak şekilde güncellendi.
- **Varsayılan Atölye Görünümü:** Adım 2 (*Sticker Atölyesi*) artık doğrudan **Sayfaya Göre** gruplu görünümle açılıyor.

### Düzeltildi
- **Gerçek Zamanlı 60 FPS WYSIWYG Fırça:** Eski yeşil/kırmızı opak boya katmanı kaldırıldı; **Silgi** ile boyanan alanlar anında şeffaf hale gelirken **Geri Getir** modunda %26 saydam orijinal alt katman (hayalet kılavuz) üzerinde eksik ayak/kanat pikselleri doğrudan gerçek renkleriyle boyanıyor; adım adım **↩ Geri Al** geçmişi eklendi.
- **Mobil Araç Çubuğu Taşması:** `390px` mobil ekranlarda Adım 2 araç çubuğundaki yatay taşma giderildi.

## [2.0.0] — 2026-12-29
### Değiştirildi
- **3 Adımlı Sadeleştirilmiş Stüdyo Akışı:** Eski 4 adımlı (2A/2B/3 tekrarına düşen) yapı; **1. Görselleri Topla (sayfa rolü seçimiyle)** → **2. Sticker Atölyesi (tek birleşik şeffaf kontrol + düzenleyici)** → **3. Baskı Sayfaları** olarak yeniden tasarlandı.
- **Çok Renkli & Desenli Arka Plan Ayırma Motoru:** `opencv-python-headless` ve çoklu çeyrek palet kümelemesi (`_general_split_patterned_bg_boxes`) ile puantiyeli, çizgili, kareli ve ince çerçeveli çoklu sticker sayfalarının ayrımı büyük ölçüde güçlendirildi.

### Eklendi
- **Yerel AI Segmentasyon (`u2netp` ONNX — 0 Token):** `onnxruntime` üzerinden tamamen yerel çalışan ~4.4 MB `u2netp` modeli eklendi (`Dockerfile` içine ön yüklemeli). Desenli/karmaşık arka planlarda tek tıkla **✨ Yerel AI ile Kes** ve **✨ AI Ayır** desteği sağlandı.
- **Gelişmiş İnteraktif Sticker Düzenleyici (`#tune-modal`):**
  - **Sihirli Değnek:** Görselde tıklanan arka plan rengini bölgesel veya tüm görselde (puantiye/nokta temizliği için) tek tıkla silme.
  - **Geri Getir / Sil Fırçası:** HTML5 Canvas üzerinde yeşil fırça ile kesilen ince ayak/kanatları ham görselden geri boyama, kırmızı fırça ile kalan lekeleri silme.
- **Sayfaya Göre Gruplu Görünüm & Manuel Kutuyla Sticker Kesme (`#crop-modal`):**
  - Atölyede kaynak sayfa bazında gruplama; tek tıkla **✂ Kutuyla Kes**, **✨ AI Ayır**, **Yeniden Ayır** ve **Tam Sayfa Yap** aksiyonları.
  - Herhangi bir kaynak sayfa üzerinde dikdörtgen çizerek yeni sticker ekleme (`POST /api/manual-crop`).
- **Otomatik Oturum Temizliği:** `webapp/sessions/` klasöründeki eski/boş geçici oturumları otomatik temizleyen zaman aşımı mekanizması (`cleanup_old_sessions`) eklendi.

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
