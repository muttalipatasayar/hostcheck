// Bir rengin saydam sürümü — hem hex hem var(--token) ile çalışır.
//
// Eski kod saydamlığı hex'e iki hane ekleyerek veriyordu (`${renk}30`). Renkler
// HostCheck Tonal token'larına (var(--error) …) taşınınca bu geçersiz CSS
// üretir ("var(--error)30") ve tarayıcı kuralı sessizce yok sayar. color-mix
// ikisini de kabul eder.
export function saydam(renk, yuzde) {
  const p = Math.max(0, Math.min(100, Math.round(yuzde)))
  return `color-mix(in srgb, ${renk} ${p}%, transparent)`
}

// Kullanıcının seçtiği bir rengi METİN olarak okunur kılar: tonu korur, %45
// oranında ana metin rengiyle (on-surface) koyulaştırır. Hazır Yanıtlar'ın
// kategori renkleri veritabanında hex olarak saklanıyor ve ham hâlleri beyaz
// zeminde 4,5:1'i tutmuyordu (#3b7eff 3,7:1, #f59e0b 2,1:1). Karışım en açık
// paletteki renkte (sarı) bile ~5:1 verir; tests/tasarim.test.mjs ölçer.
export function metinRengi(renk) {
  return `color-mix(in srgb, ${renk} 55%, var(--on-surface))`
}
