"""
NESİNE FUTBOL ORAN BOTU
=======================
Her çalıştığında:
  1) Nesine bülteninden başlamamış TÜM futbol maçlarını çeker ve her maç için şu oranların
     en güncel halini saklar (maç başlayınca bültenden düştüğü için son kayıt = başlamadan
     önceki son oran):
        MS 1/X/2, İlk Yarı/Maç Sonucu (9 seçenek), 1. Yarı Sonucu 1/X/2, 2,5 Alt/Üst
  2) Oranlar değiştiyse o anı "oran_gecmisi" tablosuna da yazar (oran hareketleri).
  3) Bitmiş maçların ilk yarı ve normal süre skorlarını çekip İY/MS sonucunu yazar.
  4) maclar.csv dosyasını günceller (Excel'de açılabilir).
  5) İY/MS'i açık olan maçlarda bültendeki BÜTÜN iddiaların (yüzlerce seçenek) son oranını ve
     ilk görülen oranını "tum_oranlar" tablosuna yazar. Böylece ileride "şu iddianın oranı şu
     seviyedeyken İY/MS şu sonuç daha sık geliyor mu" taraması yapılabilir (tarama.py).

Kullanım:
    python nesine_bot.py          -> bir kez çalışır (Windows Görev Zamanlayıcı 5 dakikada bir çalıştırır)
    python nesine_bot.py durum    -> kaç maç kayıtlı, son çalışma ne zaman, kısa özet
    python nesine_bot.py bulut    -> GitHub Actions'ta çalışma şekli: CSV yazmaz; bilgisayarın
                                     indirdiği (indirildi.txt) bitmiş maçları buluttaki veriden siler

Dosyalar (bu klasörde):
    nesine.db        tüm veriler (SQLite)
    maclar.csv       her maç tek satır, son oranlar + sonuçlar (Excel için ; ayraçlı)
    oran_gecmisi.csv oranların her değiştiği an
    bot.log          çalışma günlüğü
"""
import gzip, json, os, sqlite3, sys, time, traceback, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "nesine.db")
LOG = os.path.join(HERE, "bot.log")
LOCK = os.path.join(HERE, ".bot.lock")
TR = timezone(timedelta(hours=3))
# Doğrudan adres en güncel bülteni verir; CDN kopyası dakikalarca eski olabiliyor (sadece yedek).
BULTEN = ["https://bulten.nesine.com/api/bulten/getprebultenfull",
          "https://cdnbulten.nesine.com/api/bulten/getprebultenfull"]
SONUC = "https://ls.nesine.com/api/v2/LiveScore/GetUnliveMatches?sportType=1&date={}"
SONUC_ARALIK_DK = 20          # sonuçları en fazla bu sıklıkta kontrol et
SONUC_BEKLEME = timedelta(hours=2, minutes=15)   # maç saatinden bu kadar sonra sonucu ara
SONUC_VAZGEC = timedelta(days=3)                  # bu süre geçtiyse "sonuç yok" de

IYMS = ["1/1", "1/X", "1/2", "X/1", "X/X", "X/2", "2/1", "2/X", "2/2"]
IYMS_COL = ["iyms_" + x.replace("/", "_") for x in IYMS]          # iyms_1_1 ... iyms_2_2
ORAN_COLS = ["ms1", "msx", "ms2", *IYMS_COL, "iy1", "iyx", "iy2", "alt25", "ust25"]

def now():
    return datetime.now(TR)

def log(msg):
    line = f"{now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 2_000_000:   # 2 MB'ı geçince eskisini sakla
            os.replace(LOG, LOG + ".eski")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass

def get_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Accept": "application/json", "Accept-Encoding": "gzip",
        "Origin": "https://www.nesine.com", "Referer": "https://www.nesine.com/"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    return json.loads(data.decode("utf-8"))

def connect():
    con = sqlite3.connect(DB, timeout=30)
    oc = ", ".join(f"{c} REAL" for c in ORAN_COLS)
    con.executescript(f"""
    CREATE TABLE IF NOT EXISTS maclar (
        kod INTEGER PRIMARY KEY, mac_saati TEXT, ulke TEXT, lig TEXT, ev TEXT, deplasman TEXT,
        {oc},
        ilk_kayit TEXT, son_kayit TEXT, kayit_sayisi INTEGER DEFAULT 0,
        iy_skor TEXT, ms_skor TEXT, iy_sonuc TEXT, ms_sonuc TEXT, iyms_sonuc TEXT,
        durum TEXT DEFAULT 'bekliyor');
    CREATE TABLE IF NOT EXISTS oran_gecmisi (
        kod INTEGER, kayit_saati TEXT, {oc}, PRIMARY KEY (kod, kayit_saati));
    CREATE TABLE IF NOT EXISTS ayar (anahtar TEXT PRIMARY KEY, deger TEXT);
    CREATE TABLE IF NOT EXISTS tum_oranlar (
        kod INTEGER, mtid INTEGER, sov REAL, n INTEGER, ad TEXT, oran REAL, ilk_oran REAL,
        PRIMARY KEY (kod, mtid, sov, n)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS iddia_adlari (mtid INTEGER, n INTEGER, iddia TEXT, secenek TEXT,
        PRIMARY KEY (mtid, n));
    CREATE TABLE IF NOT EXISTS istatistik (
        kod INTEGER PRIMARY KEY, mac_saati TEXT, lig TEXT, ev TEXT, deplasman TEXT, iy_skor TEXT, ms_skor TEXT,
        korner_ev INTEGER, korner_dep INTEGER, iy_korner_ev INTEGER, iy_korner_dep INTEGER, ist TEXT);
    """)
    try:   # sonradan eklenen sütun: MS iddiasının minimum kombine sayısı (MBS 1 = tek oynanabilir)
        con.execute("ALTER TABLE maclar ADD COLUMN mbs INTEGER")
    except sqlite3.OperationalError:
        pass
    for sutun in ("kart_ev", "kart_dep", "iy_kart_ev", "iy_kart_dep"):   # kart puanı: sarı 1, kırmızı 2
        try:
            con.execute(f"ALTER TABLE istatistik ADD COLUMN {sutun} INTEGER")
        except sqlite3.OperationalError:
            pass
    global OYUNCU
    isim_dosyasi = os.path.join(HERE, "market_isimleri.json")
    if os.path.exists(isim_dosyasi):
        k = json.load(open(isim_dosyasi, encoding="utf-8"))
        OYUNCU = {int(t) for t, v in k.items() if "Oyuncu" in v["T"]}
        if con.execute("SELECT COUNT(*) FROM iddia_adlari").fetchone()[0] < len(k):
            con.executemany("INSERT OR REPLACE INTO iddia_adlari VALUES (?,?,?,?)",
                            [(int(t), int(n), v["T"], ad) for t, v in k.items() for n, ad in v.get("O", {}).items()]
                            + [(int(t), 0, v["T"], None) for t, v in k.items()])
            con.commit()
    return con

OYUNCU = set()   # oyuncu iddiaları (gol atar, asist yapar...) maçtan maça karşılaştırılamaz, kaydedilmez

def tum_oranlari_kaydet(con, kod, e):
    """Maçın bültendeki bütün seçeneklerini yaz (son oran güncellenir, ilk oran korunur)."""
    rows = [(kod, m["MTID"], m.get("SOV") or 0.0, x["N"], x.get("ON"), x["O"], x["O"])
            for m in e.get("MA") or [] if m["MTID"] not in OYUNCU
            for x in m.get("OCA", []) if x.get("O") and x["O"] > 1]
    con.executemany("""INSERT INTO tum_oranlar VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT (kod, mtid, sov, n) DO UPDATE SET oran = excluded.oran""", rows)
    return len(rows)

# ------------------------------------------------------------------ oranlar
def oranlari_al(e):
    """Bir maçın istenen oranlarını sözlük olarak döndürür (olmayanlar None)."""
    o = dict.fromkeys(ORAN_COLS)
    for m in e.get("MA") or []:
        t, sov = m.get("MTID"), m.get("SOV")
        odds = {x["N"]: x["O"] for x in m.get("OCA", [])}
        if t == 1:                                   # Maç Sonucu
            o["ms1"], o["msx"], o["ms2"] = odds.get(1), odds.get(2), odds.get(3)
        elif t == 5:                                 # İlk Yarı / Maç Sonucu
            for n, col in enumerate(IYMS_COL, start=1):
                o[col] = odds.get(n)
        elif t == 7:                                 # 1. Yarı Sonucu
            o["iy1"], o["iyx"], o["iy2"] = odds.get(1), odds.get(2), odds.get(3)
        elif t == 12 and sov == 2.5:                 # 2,5 Alt/Üst
            o["alt25"], o["ust25"] = odds.get(1), odds.get(2)
    return o

def bulteni_kaydet(con):
    b = None
    for url in BULTEN:
        try:
            b = get_json(url); break
        except Exception as ex:
            log(f"Bülten alınamadı ({url}): {ex}")
    if b is None:
        return
    # Eski bir kopya gelirse (sürüm numarası öncekinden küçük) yeni oranların üstüne yazma
    surum = int(b["sg"].get("oddVersion") or 0)
    onceki = con.execute("SELECT deger FROM ayar WHERE anahtar='oran_surumu'").fetchone()
    if onceki and surum < int(onceki[0]):
        log(f"Bülten kopyası eski (sürüm {surum} < {onceki[0]}), atlandı"); return
    con.execute("INSERT OR REPLACE INTO ayar VALUES ('oran_surumu', ?)", (str(surum),))
    ligler = {l["LID"]: (l.get("N"), l.get("CC")) for l in b["sg"].get("LA", [])}
    simdi = now(); simdi_s = f"{simdi:%Y-%m-%d %H:%M:%S}"; simdi_ms = simdi.timestamp() * 1000
    yeni = guncel = degisen = secenek = 0
    for e in b["sg"]["EA"]:
        if e.get("TYPE") != 1 or not e.get("HN"):     # TYPE 1 = futbol maçı
            continue
        esd = e.get("ESD") or 0
        if esd <= simdi_ms:                          # başlamış maç: son oranı bozma
            continue
        o = oranlari_al(e)
        if o["ms1"] is None and o["iyms_1_1"] is None:
            continue
        lig, ulke = ligler.get(e.get("LC"), (str(e.get("LC")), ""))
        saat = datetime.fromtimestamp(esd / 1000, TR).strftime("%Y-%m-%d %H:%M")
        kod = e["C"]
        if o["iyms_1_1"] is not None:
            secenek += tum_oranlari_kaydet(con, kod, e)
        eski = con.execute(f"SELECT {', '.join(ORAN_COLS)} FROM maclar WHERE kod=?", (kod,)).fetchone()
        if eski is None:
            con.execute(f"""INSERT INTO maclar (kod, mac_saati, ulke, lig, ev, deplasman, {', '.join(ORAN_COLS)},
                            ilk_kayit, son_kayit, kayit_sayisi) VALUES (?,?,?,?,?,?,{','.join('?'*len(ORAN_COLS))},?,?,1)""",
                        (kod, saat, ulke, lig, e["HN"], e.get("AN"), *[o[c] for c in ORAN_COLS], simdi_s, simdi_s))
            yeni += 1; changed = True
        else:
            # bültende bir seçenek geçici kapanırsa (None) eski değeri koru
            birlesik = {c: (o[c] if o[c] is not None else eski[i]) for i, c in enumerate(ORAN_COLS)}
            changed = any(birlesik[c] != eski[i] for i, c in enumerate(ORAN_COLS))
            con.execute(f"""UPDATE maclar SET mac_saati=?, ulke=?, lig=?, ev=?, deplasman=?,
                            {', '.join(f'{c}=?' for c in ORAN_COLS)}, son_kayit=?, kayit_sayisi=kayit_sayisi+1
                            WHERE kod=? AND durum='bekliyor'""",
                        (saat, ulke, lig, e["HN"], e.get("AN"), *[birlesik[c] for c in ORAN_COLS], simdi_s, kod))
            guncel += 1
            o = birlesik
        mbs = next((m.get("MBS") for m in e.get("MA") or [] if m.get("MTID") == 1), None) or e.get("EMBS")
        if mbs is not None:
            con.execute("UPDATE maclar SET mbs=? WHERE kod=? AND durum='bekliyor'", (mbs, kod))
        if changed:
            con.execute(f"INSERT OR IGNORE INTO oran_gecmisi (kod, kayit_saati, {', '.join(ORAN_COLS)}) VALUES (?,?,{','.join('?'*len(ORAN_COLS))})",
                        (kod, simdi_s, *[o[c] for c in ORAN_COLS]))
            degisen += 1
    con.commit()
    log(f"Bülten: {yeni} yeni maç, {guncel} maç güncellendi, {degisen} oran değişikliği kaydedildi, {secenek} iddia seçeneği güncellendi")

# ------------------------------------------------------------------ sonuçlar
def sonuc_listesi(gun):
    d = get_json(SONUC.format(gun))
    res, stack = {}, [d]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if "C" in x and "ES" in x and "ST" in x:
                res[x["C"]] = x
            else:
                stack.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            stack.extend(x)
    return res

ISTATISTIK_ARALIK = timedelta(minutes=60)
ISTATISTIK_GERI_GUN = 14            # sonuç servisi yaklaşık 2 haftayı tutuyor

def istatistik_kaydet(con, gun_sayisi=None):
    """Biten BÜTÜN futbol maçlarının istatistiklerini (korner vb.) kaydet. Oranı olmayan maçlar da dahil:
    takımların korner geçmişi bunlardan çıkar. Servis sadece ~2 hafta geriye gittiği için sürekli toplanmalı.
    ist sütunu: 'kod:ev:dep;...'  (1 = korner, 14 = 1. yarı korner, 15 = 2. yarı korner; 0 olan değerler
    serviste hiç yazılmıyor)."""
    son = con.execute("SELECT deger FROM ayar WHERE anahtar='son_istatistik'").fetchone()
    simdi = now()
    if gun_sayisi is None and son and simdi - datetime.fromisoformat(son[0]) < ISTATISTIK_ARALIK:
        return
    bos = con.execute("SELECT COUNT(*) FROM istatistik").fetchone()[0] == 0 and not son
    gunler = [(simdi - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(gun_sayisi or (ISTATISTIK_GERI_GUN if bos else 2))]
    satir = []
    for g in gunler:
        try:
            res = sonuc_listesi(g)
        except Exception as ex:
            log(f"{g} istatistikleri alınamadı: {ex}"); continue
        for kod, ev in res.items():
            if ev.get("ST") not in ("MS", "UZT", "PEN") or not (ev.get("SE") or ev.get("MEWS") or ev.get("ME")):
                continue
            se = {}
            for x in ev["SE"]:
                try:
                    se[int(x["ET"])] = (float(x["H"]), float(x["A"]))
                except (TypeError, ValueError, KeyError):
                    pass
            sk = {x["T"]: (x["H"], x["A"]) for x in ev.get("ES", [])}
            ht, ft = sk.get(2), sk.get(3) or sk.get(1)
            k = se.get(1); iyk = se.get(14, (0, 0)) if k else None
            md = (ev.get("MD") or "")[:16].replace("T", " ")
            # kart puanı (sarı 1, kırmızı 2) olay listesinden: T 5 sarı, 6 kırmızı, 7 ikinci sarıdan kırmızı;
            # TS 1 ev / 2 deplasman; S 2 = 1. yarı
            olay = [x for x in (ev.get("MEWS") or []) + (ev.get("ME") or []) if x.get("T") in (5, 6, 7) and x.get("TS") in (1, 2)]
            if olay:
                kp = [sum(1 if x["T"] == 5 else 2 for x in olay if x["TS"] == t) for t in (1, 2)]
                ikp = [sum(1 if x["T"] == 5 else 2 for x in olay if x["TS"] == t and x.get("S") == 2) for t in (1, 2)]
            elif 3 in se or 4 in se:
                kp = [int(se.get(3, (0, 0))[i] + 2 * se.get(4, (0, 0))[i]) for i in (0, 1)]; ikp = [None, None]
            else:
                kp = ikp = [None, None]
            satir.append((kod, md, ev.get("L"), ev.get("HTTR") or ev.get("HT"), ev.get("ATTR") or ev.get("AT"),
                          f"{ht[0]}-{ht[1]}" if ht else None, f"{ft[0]}-{ft[1]}" if ft else None,
                          *(map(int, k) if k else (None, None)), *(map(int, iyk) if iyk else (None, None)),
                          ";".join(f"{e}:{h:g}:{a:g}" for e, (h, a) in sorted(se.items())), *kp, *ikp))
    con.executemany("""INSERT OR REPLACE INTO istatistik (kod, mac_saati, lig, ev, deplasman, iy_skor, ms_skor, korner_ev,
                       korner_dep, iy_korner_ev, iy_korner_dep, ist, kart_ev, kart_dep, iy_kart_ev, iy_kart_dep)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", satir)
    con.execute("INSERT OR REPLACE INTO ayar VALUES ('son_istatistik', ?)", (simdi.isoformat(),))
    con.commit()
    log(f"İstatistik: {len(satir)} biten maçın istatistiği kaydedildi ({len(gunler)} gün)")

def isaret(h, a):
    return "1" if h > a else "X" if h == a else "2"

def sonuclari_guncelle(con):
    son = con.execute("SELECT deger FROM ayar WHERE anahtar='son_sonuc_kontrol'").fetchone()
    simdi = now()
    if son and simdi - datetime.fromisoformat(son[0]) < timedelta(minutes=SONUC_ARALIK_DK):
        return
    sinir = (simdi - SONUC_BEKLEME).strftime("%Y-%m-%d %H:%M")
    bekleyen = con.execute("SELECT kod, mac_saati FROM maclar WHERE durum='bekliyor' AND mac_saati < ?", (sinir,)).fetchall()
    con.execute("INSERT OR REPLACE INTO ayar VALUES ('son_sonuc_kontrol', ?)", (simdi.isoformat(),))
    if not bekleyen:
        con.commit(); return
    gunler = set()
    for _, s in bekleyen:
        t = datetime.strptime(s, "%Y-%m-%d %H:%M")
        gunler.update({t.strftime("%Y-%m-%d"), (t + timedelta(days=1)).strftime("%Y-%m-%d")})
    res = {}
    for g in sorted(gunler):
        try:
            res.update(sonuc_listesi(g))
        except Exception as ex:
            log(f"{g} sonuçları alınamadı: {ex}")
    biten = yok = 0
    for kod, s in bekleyen:
        ev = res.get(kod)
        if ev and ev.get("ST") in ("MS", "UZT", "PEN"):
            sk = {x["T"]: (x["H"], x["A"]) for x in ev.get("ES", [])}
            ht, ft = sk.get(2), sk.get(3) or (sk.get(1) if ev.get("ST") == "MS" else None)
            if ht and ft:
                iy, ms = isaret(*ht), isaret(*ft)
                con.execute("""UPDATE maclar SET iy_skor=?, ms_skor=?, iy_sonuc=?, ms_sonuc=?, iyms_sonuc=?, durum='bitti'
                               WHERE kod=?""", (f"{ht[0]}-{ht[1]}", f"{ft[0]}-{ft[1]}", iy, ms, f"{iy}/{ms}", kod))
                biten += 1; continue
        if simdi.replace(tzinfo=None) - datetime.strptime(s, "%Y-%m-%d %H:%M") > SONUC_VAZGEC:
            durum = f"sonuç yok ({ev.get('ST')})" if ev else "sonuç yok"
            con.execute("UPDATE maclar SET durum=? WHERE kod=?", (durum, kod)); yok += 1
    con.commit()
    log(f"Sonuçlar: {biten} maç sonuçlandı, {yok} maçın sonucu bulunamadı, {len(bekleyen) - biten - yok} maç bekliyor")

# ------------------------------------------------------------------ dışa aktarma
def csv_yaz(con):
    import csv
    def yaz(dosya, sorgu):
        cur = con.execute(sorgu)
        cols = [c[0] for c in cur.description]
        tmp = os.path.join(HERE, dosya + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(cols)
            for row in cur:
                w.writerow([str(v).replace(".", ",") if isinstance(v, float) else ("" if v is None else v) for v in row])
        try:
            os.replace(tmp, os.path.join(HERE, dosya))
        except PermissionError:        # dosya Excel'de açıksa bir sonraki çalışmada yazılır
            os.remove(tmp); log(f"{dosya} açık olduğu için güncellenemedi (Excel'i kapatınca güncellenir)")
    yaz("maclar.csv", "SELECT * FROM maclar ORDER BY mac_saati, lig, kod")
    yaz("oran_gecmisi.csv", """SELECT g.kod, m.mac_saati, m.lig, m.ev, m.deplasman, g.* FROM oran_gecmisi g
                              JOIN maclar m USING (kod) ORDER BY g.kod, g.kayit_saati""")

def durum():
    con = connect()
    q = lambda s: con.execute(s).fetchone()[0]
    print(f"Toplam maç: {q('SELECT COUNT(*) FROM maclar')}")
    for d, n in con.execute("SELECT durum, COUNT(*) FROM maclar GROUP BY durum"):
        print(f"  {d}: {n}")
    print(f"İY/MS oranı olan maç: {q('SELECT COUNT(*) FROM maclar WHERE iyms_1_1 IS NOT NULL')}")
    print(f"Oran değişikliği kaydı: {q('SELECT COUNT(*) FROM oran_gecmisi')}")
    print(f"Bütün iddialar: {q('SELECT COUNT(DISTINCT kod) FROM tum_oranlar')} maçta {q('SELECT COUNT(*) FROM tum_oranlar')} seçenek")
    print(f"İlk kayıt: {q('SELECT MIN(ilk_kayit) FROM maclar')} | Son kayıt: {q('SELECT MAX(son_kayit) FROM maclar')}")
    if os.path.exists(LOG):
        print("\nSon günlük satırları:")
        print("".join(open(LOG, encoding="utf-8").readlines()[-6:]))

def bulut_temizle(con):
    """Bilgisayara indirilmiş bitmiş maçları buluttaki veritabanından sil (veri herkese açık kalmasın, küçük kalsın)."""
    f = os.path.join(HERE, "indirildi.txt")
    if not os.path.exists(f):
        return
    kodlar = [int(x) for x in open(f, encoding="utf-8").read().split() if x.isdigit()]
    if not kodlar:
        return
    con.execute("CREATE TEMP TABLE IF NOT EXISTS sil (kod INTEGER PRIMARY KEY)")
    con.execute("DELETE FROM sil")
    con.executemany("INSERT OR IGNORE INTO sil VALUES (?)", [(k,) for k in kodlar])
    secim = "kod IN (SELECT m.kod FROM maclar m JOIN sil USING (kod) WHERE m.durum != 'bekliyor')"
    n = con.execute(f"SELECT COUNT(*) FROM maclar WHERE {secim}").fetchone()[0]
    for tablo in ("oran_gecmisi", "tum_oranlar", "maclar"):
        con.execute(f"DELETE FROM {tablo} WHERE {secim}")
    con.execute("DELETE FROM istatistik WHERE kod IN (SELECT kod FROM sil)")
    con.commit()
    con.execute("VACUUM")
    if n:
        log(f"Bulut: bilgisayara indirilmiş {n} bitmiş maç silindi")

def main(bulut=False):
    # aynı anda iki kopya çalışmasın
    if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < 15 * 60:
        log("Önceki çalışma sürüyor, atlandı"); return
    open(LOCK, "w").close()
    try:
        con = connect()
        for adim in ((bulteni_kaydet, sonuclari_guncelle, istatistik_kaydet, bulut_temizle) if bulut else (bulteni_kaydet, sonuclari_guncelle, istatistik_kaydet, csv_yaz)):
            try:
                adim(con)
            except Exception as ex:
                log(f"HATA ({adim.__name__}): {ex}\n{traceback.format_exc()}")
        con.close()
    finally:
        os.remove(LOCK)

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "durum":
        durum()
    else:
        main(bulut=len(sys.argv) > 1 and sys.argv[1] == "bulut")
