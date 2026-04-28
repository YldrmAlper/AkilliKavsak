import os
import sys
import threading
from flask import Flask, render_template, jsonify, request
import traci

# SUMO_HOME kontrolü
if 'SUMO_HOME' in os.environ:
    tools = os.path.join(os.environ['SUMO_HOME'], 'tools')
    sys.path.append(tools)
else:
    sys.exit("Lütfen bilgisayarınızda 'SUMO_HOME' ortam değişkeninin tanımlı olduğundan emin olun.")

app = Flask(__name__)

# Ayarlar
KAVSAK_ID = "cluster_288337617_75222173_94030658_94036358"
FAZ_0 = 0 # Kuzey-Güney Yeşil
FAZ_2 = 2 # Doğu-Batı Yeşil

MAX_BEKLEME_SURESI = 90
MIN_YESIL_SURESI = 5
MAX_YESIL_SURESI = 40
ALGI_MESAFESI = 150 # Sadece kavşağa 150 metre veya daha yakın olan araçları say!

AGIRLIKLAR = {"otomobil": 1, "tir": 3, "otobus": 5}
ACIL_ARACLAR = ["ambulans", "polis", "itfaiye"]

# Frontend ile paylaşılacak anlık durum
state = {
    "faz_0_arac": 0,
    "faz_2_arac": 0,
    "faz_0_puan": 0,
    "faz_2_puan": 0,
    "guncel_faz": 0,
    "zaman": 0,
    "bekleme_grafik": [], # [zaman, ort_bekleme]
    "yakit_grafik": [],   # [zaman, toplam_yakit]
    "logs": []
}

manual_override_phase = None

def sumo_thread():
    global manual_override_phase
    sumoCmd = ["sumo-gui", "-c", "osm.sumocfg"]
    traci.start(sumoCmd)
    
    son_faz_degisimi = 0
    toplam_harcanan_yakit = 0.0
    
    while traci.simulation.getMinExpectedNumber() > 0:
        traci.simulationStep()
        zaman = traci.simulation.getTime()
        
        if zaman % 1.0 == 0:
            bagli_seritler = traci.trafficlight.getControlledLanes(KAVSAK_ID)
            guncel_faz = traci.trafficlight.getPhase(KAVSAK_ID)
            
            # Sarı ışıktaysak müdahale etme
            if guncel_faz in [1, 3]:
                continue
                
            acil_durum_fazi = None
            cok_bekleyen_fazi = None
            faz_0_puani = 0
            faz_2_puani = 0
            faz_0_arac = 0
            faz_2_arac = 0
            
            toplam_bekleme = 0
            arac_sayisi = 0
            gorulen_araclar = set()
            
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
                    arac_sayisi += 1
                    
                    tip = traci.vehicle.getTypeID(arac)
                    bekleme = traci.vehicle.getAccumulatedWaitingTime(arac)
                    toplam_bekleme += bekleme
                    
                    # Yakıt tüketimi hesabı (ml cinsinden, litreye çevirelim)
                    yakit_ml = traci.vehicle.getFuelConsumption(arac)
                    if yakit_ml > 0:
                        toplam_harcanan_yakit += (yakit_ml / 1000.0)
                    
                    if serit_index in [0, 1, 2, 3, 4, 8, 9, 10, 11, 12]:
                        hangi_faz = FAZ_0
                    else:
                        hangi_faz = FAZ_2
                        
                    if tip in ACIL_ARACLAR:
                        acil_durum_fazi = hangi_faz
                    if bekleme > MAX_BEKLEME_SURESI:
                        cok_bekleyen_fazi = hangi_faz
                        
                    puan = AGIRLIKLAR.get(tip, 1)
                    if traci.vehicle.getSpeed(arac) < 2.0:
                        if hangi_faz == FAZ_0:
                            faz_0_puani += puan
                            faz_0_arac += 1
                        else:
                            faz_2_puani += puan
                            faz_2_arac += 1

            aktif_faz_suresi = zaman - son_faz_degisimi
            
            # Web arayüzü için durumu güncelle
            state["faz_0_arac"] = faz_0_arac
            state["faz_2_arac"] = faz_2_arac
            state["faz_0_puan"] = faz_0_puani
            state["faz_2_puan"] = faz_2_puani
            state["guncel_faz"] = guncel_faz
            state["zaman"] = zaman
            
            # Grafikler için veri ekle
            if arac_sayisi > 0:
                ort_bekleme = toplam_bekleme / arac_sayisi
                state["bekleme_grafik"].append({"x": zaman, "y": round(ort_bekleme, 2)})
            
            state["yakit_grafik"].append({"x": zaman, "y": round(toplam_harcanan_yakit, 2)})
            
            # 50 veriden eskisini sil (Grafik taşmasın)
            if len(state["bekleme_grafik"]) > 50: state["bekleme_grafik"].pop(0)
            if len(state["yakit_grafik"]) > 50: state["yakit_grafik"].pop(0)
            
            # Terminal Log Formatı (Tek Satır İstenildiği Gibi)
            isik = "KUZEY-GÜNEY YEŞİL" if guncel_faz == FAZ_0 else "DOĞU-BATI YEŞİL"
            acil_msg = "VAR!" if acil_durum_fazi is not None else "Yok"
            log_msg = f"[T:{zaman:0.0f}s] {isik} | Kuzey-Güney (Araç:{faz_0_arac}, Puan:{faz_0_puani}) | Doğu-Batı (Araç:{faz_2_arac}, Puan:{faz_2_puani}) | Acil Durum: {acil_msg}"
            
            print(log_msg)
            sys.stdout.flush()
            
            # Web dashboard terminal ekranı için log
            state["logs"].append(log_msg)
            if len(state["logs"]) > 10:
                state["logs"].pop(0)

            # --- KARAR MEKANİZMASI ---
            hedef_faz = guncel_faz
            
            # 1. Öncelik: Web Arayüzünden gelen buton basma emri
            if manual_override_phase is not None:
                hedef_faz = manual_override_phase
                manual_override_phase = None # Emri yerine getirdik, sıfırla
            else:
                # 2. Öncelik: Minimum Yeşil Süresi (Acil durum yoksa bekle)
                if acil_durum_fazi is None and aktif_faz_suresi < MIN_YESIL_SURESI:
                    continue
                
                # 3. Öncelik: Acil Durum Aracı
                if acil_durum_fazi is not None:
                    hedef_faz = acil_durum_fazi
                # 4. Öncelik: Starvation (Çok bekleyen)
                elif cok_bekleyen_fazi is not None:
                    hedef_faz = cok_bekleyen_fazi
                # 5. Öncelik: Ağırlık Puanı ve Maksimum Yeşil Süresi
                else:
                    if guncel_faz == FAZ_0:
                        if faz_2_puani > faz_0_puani + 5 or (aktif_faz_suresi > MAX_YESIL_SURESI and faz_2_puani > 0):
                            hedef_faz = FAZ_2
                    else:
                        if faz_0_puani > faz_2_puani + 5 or (aktif_faz_suresi > MAX_YESIL_SURESI and faz_0_puani > 0):
                            hedef_faz = FAZ_0

            # Geçiş yap
            if hedef_faz != guncel_faz:
                son_faz_degisimi = zaman
                sari_faz = guncel_faz + 1
                traci.trafficlight.setPhase(KAVSAK_ID, sari_faz)
                traci.trafficlight.setPhaseDuration(KAVSAK_ID, 2)

    traci.close()

# Flask Web Sunucusu Route'ları
@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/state")
def get_state():
    return jsonify(state)

@app.route("/api/override", methods=["POST"])
def override():
    global manual_override_phase
    data = request.json
    yon = data.get("yon")
    if yon == "kuzey_guney":
        manual_override_phase = FAZ_0
    elif yon == "dogu_bati":
        manual_override_phase = FAZ_2
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    # SUMO'yu arka planda (thread) çalıştır
    t = threading.Thread(target=sumo_thread)
    t.daemon = True
    t.start()
    
    # Web Dashboard'ı başlat
    print("\n" + "="*50)
    print("WEB DASHBOARD BAŞLATILDI!")
    print("Lütfen tarayıcınızdan şu adrese gidin: http://localhost:5000")
    print("="*50 + "\n")
    
    app.run(port=5000, debug=False, use_reloader=False)
