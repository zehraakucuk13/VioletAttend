# Violet Attend — Yapay düşük ışık deneyi

## Araştırma sorusu

Bir video karesi dijital olarak karartıldığında gamma düzeltmesi veya CLAHE uygulamak, Violet Attend'in o karede görünen kişileri daha doğru tanımasına yardımcı oluyor mu?

## Veri ve yöntem

- Girdi, projedeki **23,62 saniyelik voleybol demo videosu**. Videodan seçilen **20 kare** değerlendirildi. Kare numaraları sıfır tabanlıdır.
- Beklenen kimlikler, orijinal karelerdeki forma numaraları ve kadro sırası kontrol edilerek model tahminlerinden önce kaydedildi. Etiketlerde **16 farklı kişi** ve **68 kişi–kare eşleşmesi** var. Kadraj kenarında kısmen görünen **8 kişi–kare örneği** dört koşuldan da çıkarıldı. Aynı kişinin farklı karelerde görünmesi ayrı bir örnek sayıldı.
- Her koşulda önceden eğitilmiş **YuNet + SFace**, **112 referans fotoğrafı**, aynı kare boyutlandırması, **0,42 benzerlik eşiği** ve **0,04 minimum aday farkı** kullanıldı. Sonradan eklenen kullanıcı profilleri deney galerisine dahil edilmedi.
- **Original** orijinal kareyi; **Dark** piksel yoğunluğu 0,40 ile çarpılmış kareyi; **Dark + Gamma** karanlık karede 0,55 üssüyle düzeltilen görüntüyü; **Dark + CLAHE** karanlık karenin LAB renk uzayındaki L kanalına, 2,0 kırpma sınırı ve 8 × 8 grid ile CLAHE uygulanmış görüntüyü ifade eder.
- Karedeki tanınan kimlik listesi, elle yazılmış listeyle karşılaştırıldı. İki liste aynı olduğunda kare **tam doğru** sayıldı. Bu ölçüm, yüz kutusunun doğruluğunu veya oturumun çoklu kare doğrulamasını ölçmez.

## Ölçülen sonuçlar

| Koşul | Doğru eşleşme | Kaçırılan | Ek/yanlış eşleşme | Recall | F1 | Tam doğru kare | İşlem FPS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 65 | 3 | 0 | %95,59 | %97,74 | 19/20 | 12,36 |
| Dark | 65 | 3 | 0 | %95,59 | %97,74 | 18/20 | 12,45 |
| Dark + Gamma | 64 | 4 | 0 | %94,12 | %96,97 | 18/20 | 12,31 |
| Dark + CLAHE | 66 | 2 | 0 | %97,06 | %98,51 | 19/20 | 11,29 |

Dört koşulda da sayılan tahminler arasında ek kimlik bulunmadığı için bu örneklemde precision %100 çıktı. İşlem FPS, bu bilgisayardaki ön işleme ve model çıkarımı süresinden hesaplandı. Video açma, çözme, ilk boyutlandırma ve tarayıcı çizimi hariç tutuldu.

## Yorum

CLAHE, karartılmış temel koşula göre **bir ek doğru eşleşme** sağladı (65 → 66). F1 skoru **0,77 yüzde puan** arttı, işlem hızı **12,45 → 11,29 FPS** düştü. Gamma düzeltmesi bu ayarda bir eşleşme kaybettirdi (65 → 64). Örneğin **789. karede** sistem karartılmış temel koşulda Deniz Uyanık'ı kaçırdı, CLAHE sonrasında tanıdı.

Karartma tek başına toplam doğru eşleşme sayısını değiştirmedi. Tam doğru kare sayısı 19'dan 18'e düştü ve kaçırılan kimliklerin dağılımı değişti.

Bu çalışma **tek video ve 20 örnek kareyle** sınırlıdır. Kareler aynı videodan geldiği için bağımsız kayıtlar gibi düşünülmemelidir. Yapay karartma gerçek düşük ışığın sensör gürültüsünü, hareket bulanıklığını veya ışık yönünü taklit etmez. Yabancı kişi reddetme performansı ayrıca ölçülmedi. Bir ek eşleşme, CLAHE'nin her koşulda işe yaradığını veya varsayılan olarak açılması gerektiğini göstermek için yeterli değildir.

Önceki **71 kare / 16 kişinin tamamı** demo testi ayrı bir uçtan uca yoklama testiydi. Buradaki **20 kare / 68 beklenen kişi–kare eşleşmesi**, ön işlemenin etkisini ölçmek için yapılan kare bazlı deneydir.

## Yeniden çalıştırma

Proje klasöründen çalıştırılır. Hazır demo galerisinin yerel veritabanına yüklenmiş olması gerekir. Deney veritabanını salt okunur açar.

    python scripts/compare_preprocessing.py --video volleyball_team_demo.mp4 --labels experiments/volleyball_frame_labels.json --group "Volleyball Team" --bundled-demo-only --simulate-low-light --output-dir experiments/reproduced_run

Bu klasördeki metrics.csv ölçüm tablosunu, results.json ise kare bazında beklenen ve tahmin edilen isimleri içerir.

## English text for the presentation

We evaluated four input conditions on the same 20 manually annotated frames of the held-out volleyball demo video. The reference gallery, matching thresholds, and pretrained YuNet and SFace models stayed fixed. The original and digitally darkened frames each produced 65 correct identity matches out of 68 expected person-frame instances. Gamma correction produced 64, and CLAHE produced 66. CLAHE improved F1 from 97.74% to 98.51% over the dark baseline, with processing speed decreasing from 12.45 to 11.29 FPS on our test machine. The gain was one additional match. The findings describe digitally simulated low light in one demo video.
