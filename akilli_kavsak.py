import os
import sys
import traci

# SUMO_HOME kontrolü: TraCI kütüphanesini bulmak için gerekli
if 'SUMO_HOME' in os.environ:
    tools = os.path.join(os.environ['SUMO_HOME'], 'tools')
    sys.path.append(tools)
else:
    sys.exit("Lütfen bilgisayarınızda 'SUMO_HOME' ortam değişkeninin tanımlı olduğundan emin olun.")

# Ayarlar
KAVSAK_ID = "cluster_288337617_75222173_94030658_94036358" # Sizin haritanızdaki ana kavşağın ID'si
FAZ_0 = 0 # Kuzey-Güney (veya 1. Eksen) Yeşil
FAZ_2 = 2 # Doğu-Batı (veya 2. Eksen) Yeşil

MAX_BEKLEME_SURESI = 90  # Bir aracın en fazla bekleyeceği süre (Saniye)
MIN_YESIL_SURESI = 5     # Işık yandığında en az kaç saniye yeşil kalacak (Saniye)
MAX_YESIL_SURESI = 40    # Bir yönün en fazla ne kadar süre yeşil kalacağı (Saniye)
ALGI_MESAFESI = 150      # Sadece kavşağa 150 metre veya daha yakın olan araçları say!

AGIRLIKLAR = {
    "otomobil": 1,
    "tir": 3,
    "otobus": 5
}
ACIL_ARACLAR = ["ambulans", "polis", "itfaiye"]

son_faz_degisimi = 0

def run():
    # SUMO'yu başlat
    sumoCmd = ["sumo-gui", "-c", "osm.sumocfg"]
    traci.start(sumoCmd)
    
    # Simülasyon döngüsü
    while traci.simulation.getMinExpectedNumber() > 0:
        traci.simulationStep()
        
        # Simülasyon zamanını al
        zaman = traci.simulation.getTime()
        
        # Saniyede bir kontrol et (Optimizasyon için)
        if zaman % 1.0 == 0:
            akilli_yonetim()

    traci.close()

def akilli_yonetim():
    global son_faz_degisimi
    # Kavşağa giren şeritleri ve o anki durumu al
    bagli_seritler = traci.trafficlight.getControlledLanes(KAVSAK_ID)
    guncel_faz = traci.trafficlight.getPhase(KAVSAK_ID)
    
    # Eğer sarı ışıktaysak (faz 1 ve 3) müdahale etme, yeşile dönmesini bekle
    if guncel_faz in [1, 3]:
        return
        
    acil_durum_fazi = None
    cok_bekleyen_fazi = None
    
    faz_0_puani = 0
    faz_2_puani = 0

    # Benzersiz araçları takip etmek için (aynı araç farklı şerit indekslerinde sayılmasın diye)
    gorulen_araclar = set()

    # Şeritleri tek tek gezip araçları analiz edelim
    for serit_index, serit in enumerate(bagli_seritler):
        araclar = traci.lane.getLastStepVehicleIDs(serit)
        serit_uzunlugu = traci.lane.getLength(serit) # Şeridin toplam uzunluğu
        
        for arac in araclar:
            if arac in gorulen_araclar:
                continue
                
            # Mesafe Kontrolü: Araç kavşağa ne kadar uzak?
            arac_konumu = traci.vehicle.getLanePosition(arac)
            kavsaga_uzaklik = serit_uzunlugu - arac_konumu
            
            # Eğer araç algı mesafesinden uzaktaysa hiç hesaba katma!
            if kavsaga_uzaklik > ALGI_MESAFESI:
                continue

            gorulen_araclar.add(arac)
            
            tip = traci.vehicle.getTypeID(arac)
            bekleme = traci.vehicle.getAccumulatedWaitingTime(arac)
            
            # Doğru eşleştirme: Haritadaki gerçek şerit indekslerine göre!
            # 0-4 ve 8-12 indeksleri Faz 0'da yeşil yanıyor
            if serit_index in [0, 1, 2, 3, 4, 8, 9, 10, 11, 12]:
                hangi_faz = FAZ_0
            else:
                hangi_faz = FAZ_2
            
            # 1. KURAL: Acil durum aracı tespiti
            if tip in ACIL_ARACLAR:
                acil_durum_fazi = hangi_faz
            
            # 2. KURAL: Maksimum bekleme süresi aşımı
            if bekleme > MAX_BEKLEME_SURESI:
                cok_bekleyen_fazi = hangi_faz
                
            # 3. KURAL: Ağırlık Puanı Hesaplama
            puan = AGIRLIKLAR.get(tip, 1) # listede yoksa 1 puan ver
            
            # Sadece yavaşlamış/bekleyen araçları say
            if traci.vehicle.getSpeed(arac) < 2.0:
                if hangi_faz == FAZ_0:
                    faz_0_puani += puan
                else:
                    faz_2_puani += puan

    aktif_faz_suresi = traci.simulation.getTime() - son_faz_degisimi

    # Minimum yeşil süresi kontrolü (Eğer acil durum YOKSA bekle)
    if acil_durum_fazi is None and aktif_faz_suresi < MIN_YESIL_SURESI:
        return # Min süreyi doldurmadan faz değiştirmeyiz

    # Karar Verme Mekanizması
    hedef_faz = guncel_faz # Varsayılan olarak mevcut ışıkta kal

    if acil_durum_fazi is not None:
        hedef_faz = acil_durum_fazi
    elif cok_bekleyen_fazi is not None:
        hedef_faz = cok_bekleyen_fazi
    else:
        # Ağırlıklara göre karar ver
        if guncel_faz == FAZ_0:
            # Şuan FAZ_0 yanıyor. FAZ_2'ye geçmek için FAZ_2'nin puanı belirgin şekilde büyük olmalı.
            # VEYA maksimum yeşil süresi dolmuş olmalı ve FAZ_2'de en az 1 araç beklemeli.
            if faz_2_puani > faz_0_puani + 5 or (aktif_faz_suresi > MAX_YESIL_SURESI and faz_2_puani > 0):
                hedef_faz = FAZ_2
        else:
            # Şuan FAZ_2 yanıyor.
            if faz_0_puani > faz_2_puani + 5 or (aktif_faz_suresi > MAX_YESIL_SURESI and faz_0_puani > 0):
                hedef_faz = FAZ_0

    # Eğer hedef faz mevcut fazdan farklıysa ve geçiş yapılabilir durumdaysa
    if hedef_faz != guncel_faz:
        son_faz_degisimi = traci.simulation.getTime() # Süre sayacını sıfırla
        
        # Direk kırmızıdan yeşile geçilmez, araya sarı ışık fazını koymamız lazım
        sari_faz = guncel_faz + 1
        traci.trafficlight.setPhase(KAVSAK_ID, sari_faz)
        traci.trafficlight.setPhaseDuration(KAVSAK_ID, 2) # Acil duruma uyum için sarı ışık 2 saniyeye düşürüldü

if __name__ == "__main__":
    run()
