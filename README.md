# Nesine oran botu

Nesine bültenindeki başlamamış futbol maçlarının MS, İY/MS, 1. yarı, 2,5 alt/üst oranlarını ve
İY/MS'i açık maçlarda bütün iddiaların oranlarını 5 dakikada bir kaydeder; maç bitince skoru yazar.

- `.github/workflows/bot.yml`: GitHub Actions zamanlaması
- `nesine_bot.py`: bot
- Veri `veri` dalında `nesine.db` olarak tutulur. Bilgisayara indirilen bitmiş maçlar
  (`indirildi.txt`) buradan silinir; burada sadece henüz bitmemiş / indirilmemiş maçlar kalır.
