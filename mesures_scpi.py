# -*- coding: utf-8 -*-
"""
Script Python - Contrôle SCPI via LAN
  - Oscilloscope : Rohde & Schwarz RTB2004
  - Générateur   : Agilent 33521A

Ce qu'il faut installer avant de lancer ça :
    pip install pyvisa pyvisa-py

Ce que fait le script, dans l'ordre :
  1. On branche (virtuellement) les deux instruments
  2. On règle l'oscillo (2 canaux, amplitude, base de temps)
  3. On configure le générateur (sinus, 5Vpp, 0V d'offset, sweep de 10Hz à 1MHz)
  4. On mesure le peak-peak sur CH1 et CH2, plus la période
  5. Tout ça finit dans un joli fichier CSV
"""

import pyvisa
import time
import csv
import os
from datetime import datetime


# =====================================================================
# 1. CONFIG - change ces IPs selon ton réseau
# =====================================================================

OSCILLO_IP   = "10.228.134.34"
GENERATOR_IP = "10.228.134.45"

OSCILLO_ADDR   = f"TCPIP0::{OSCILLO_IP}::5025::SOCKET"
GENERATOR_ADDR = f"TCPIP0::{GENERATOR_IP}::inst0::INSTR"

# Le CSV sera créé dans le même dossier que ce script
CSV_FICHIER = "mesures_scpi.csv"

# Les fréquences qu'on va balayer (en Hz)
FREQUENCES = [10, 100, 1000, 10000, 100000, 1000000]


# =====================================================================
# 2. CONNEXION / UTILITAIRES
# =====================================================================

def connect_instrument(address, nom="Instrument"):
    """Ouvre la connexion VISA vers un instrument. Simple et efficace."""
    rm = pyvisa.ResourceManager()
    print(f"Connexion à {nom}...")
    instr = rm.open_resource(address)
    instr.timeout = 10000  # 10s avant timeout, ça devrait suffire
    if "SOCKET" in address:
        # Pour les connexions socket, on précise les fins de ligne
        instr.read_termination  = "\n"
        instr.write_termination = "\n"
    idn = instr.query("*IDN?")
    print(f"  OK : {idn.strip()}")
    return instr


def deconnecter(instr, nom="Instrument"):
    """Ferme la connexion proprement. On range après soi."""
    instr.close()
    print(f"  Connexion {nom} fermée.")


def reset(instr):
    """Remet l'instrument à zéro et vide les erreurs en attente."""
    instr.write("*RST")
    instr.write("*CLS")
    time.sleep(0.5)  # petite pause pour laisser le temps à l'instrument de souffler


def attendre_stable(secondes=0.5):
    """Une petite pause pour que l'instrument se stabilise après un changement."""
    time.sleep(secondes)


# =====================================================================
# 3. OSCILLOSCOPE R&S RTB2004
# =====================================================================

def oscillo_activer_canaux(osc, canaux_on, canaux_off=None):
    """
    Allume les canaux dans canaux_on, éteint ceux dans canaux_off.
    Exemple d'utilisation : oscillo_activer_canaux(osc, [1, 2], [3, 4])
    """
    for ch in canaux_on:
        osc.write(f"CHAN{ch}:STAT ON")
        print(f"  Oscillo CH{ch} -> ON")
    if canaux_off:
        for ch in canaux_off:
            osc.write(f"CHAN{ch}:STAT OFF")
            print(f"  Oscillo CH{ch} -> OFF")


def oscillo_regler_amplitude(osc, canal, volts_par_div):
    """
    Règle l'échelle verticale d'un canal.
    Pour un signal 5Vpp, 1V/div c'est bien pour voir quelque chose de lisible.
    """
    osc.write(f"CHAN{canal}:SCAL {volts_par_div}")
    print(f"  Oscillo CH{canal} échelle -> {volts_par_div} V/div")


def oscillo_regler_timebase(osc, freq_hz):
    """
    Ajuste la base de temps selon la fréquence du signal.
    L'idée : afficher environ 2 périodes à l'écran, ni trop ni trop peu.
    """
    periode = 1.0 / freq_hz
    # 2 périodes sur 10 divisions => T/5 par division
    s_par_div = (periode * 2) / 10
    osc.write(f"TIM:SCAL {s_par_div}")
    print(f"  Oscillo timebase -> {s_par_div:.6f} s/div  (pour {freq_hz} Hz)")


def oscillo_mesure_pkpk(osc, canal):
    """
    Mesure le peak-peak sur un canal et retourne le résultat en volts.
    Si ça plante à la conversion, on renvoie NaN pour ne pas tout crasher.
    """
    osc.write(f"MEAS{canal}:SOUR CH{canal}")
    osc.write(f"MEAS{canal}:MAIN PEAK")
    attendre_stable(0.3)
    valeur = osc.query(f"MEAS{canal}:RES?")
    try:
        v = float(valeur.strip())
    except ValueError:
        v = float("nan")  # mesure invalide, on met NaN plutôt que de planter
    print(f"  Oscillo CH{canal} Vpeak-peak = {v:.4f} V")
    return v


def oscillo_mesure_periode(osc, canal):
    """
    Mesure la période du signal sur un canal, en secondes.
    Pareil que pkpk : NaN si la valeur est illisible.
    """
    osc.write(f"MEAS{canal}:SOUR CH{canal}")
    osc.write(f"MEAS{canal}:MAIN PER")
    attendre_stable(0.3)
    valeur = osc.query(f"MEAS{canal}:RES?")
    try:
        p = float(valeur.strip())
    except ValueError:
        p = float("nan")
    print(f"  Oscillo CH{canal} Période    = {p:.6f} s  ({1/p:.2f} Hz)" if p != 0 else "  Oscillo période = N/A")
    return p


def oscillo_mesure_frequence(osc, canal):
    """
    Mesure la fréquence du signal sur un canal, en Hz.
    Toujours NaN en cas de souci de conversion.
    """
    osc.write(f"MEAS{canal}:SOUR CH{canal}")
    osc.write(f"MEAS{canal}:MAIN FREQ")
    attendre_stable(0.3)
    valeur = osc.query(f"MEAS{canal}:RES?")
    try:
        f = float(valeur.strip())
    except ValueError:
        f = float("nan")
    print(f"  Oscillo CH{canal} Fréquence  = {f:.2f} Hz")
    return f


# =====================================================================
# 4. GÉNÉRATEUR AGILENT 33521A
# =====================================================================

def gen_configurer_sinus(gen, freq_hz, amplitude_vpp=5.0, offset_v=0.0, canal=1):
    """
    Configure un signal sinus sur le générateur.
      freq_hz       : la fréquence voulue en Hz
      amplitude_vpp : amplitude peak-peak en V  (5 Vpp par défaut)
      offset_v      : décalage DC en V          (0 V par défaut)
    """
    ch = f"SOUR{canal}"
    gen.write(f"{ch}:FUNC SIN")
    gen.write(f"{ch}:FREQ {freq_hz}")
    gen.write(f"{ch}:VOLT {amplitude_vpp}")
    gen.write(f"{ch}:VOLT:OFFS {offset_v}")
    print(f"  Géné CH{canal} -> SIN {freq_hz}Hz / {amplitude_vpp}Vpp / offset {offset_v}V")


def gen_sortie(gen, etat, canal=1):
    """Active ou coupe la sortie du générateur. True = ON, False = OFF."""
    cmd = "ON" if etat else "OFF"
    gen.write(f"OUTP{canal} {cmd}")
    print(f"  Géné CH{canal} sortie -> {cmd}")


# =====================================================================
# 5. SAUVEGARDE CSV
# =====================================================================

def init_csv(fichier):
    """
    Crée le fichier CSV avec les en-têtes.
    Attention : si le fichier existe déjà, il sera écrasé sans pitié.
    """
    with open(fichier, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([
            "Timestamp",
            "Frequence_Hz",
            "Vpkpk_CH1_V",
            "Vpkpk_CH2_V",
            "Periode_CH1_s",
            "Frequence_mesuree_CH1_Hz"
        ])
    print(f"  Fichier CSV prêt : {fichier}")


def ecrire_csv(fichier, freq_hz, vpkpk_ch1, vpkpk_ch2, periode_ch1, freq_mesuree_ch1):
    """Ajoute une ligne de mesure dans le CSV. On appelle ça à chaque fréquence."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(fichier, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([
            timestamp,
            freq_hz,
            f"{vpkpk_ch1:.4f}",
            f"{vpkpk_ch2:.4f}",
            f"{periode_ch1:.8f}",
            f"{freq_mesuree_ch1:.2f}"
        ])


# =====================================================================
# 6. PROGRAMME PRINCIPAL
# =====================================================================

if __name__ == "__main__":

    # ------------------------------------------------------------------
    # On commence par brancher les instruments
    # ------------------------------------------------------------------
    print("=" * 60)
    print("  CONNEXION AUX INSTRUMENTS")
    print("=" * 60)

    osc = connect_instrument(OSCILLO_ADDR,   nom="Oscilloscope R&S RTB2004")
    gen = connect_instrument(GENERATOR_ADDR, nom="Générateur Agilent 33521A")

    # ------------------------------------------------------------------
    # Remise à zéro et configuration de base
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  INITIALISATION")
    print("=" * 60)

    reset(osc)
    reset(gen)

    # On allume CH1 (entrée) et CH2 (sortie), et on éteint CH3/CH4 qu'on n'utilise pas
    print("\n--- Configuration oscilloscope ---")
    oscillo_activer_canaux(osc, canaux_on=[1, 2], canaux_off=[3, 4])

    # 2V/div pour avoir de la marge sur un signal 5Vpp sans clipper
    oscillo_regler_amplitude(osc, 1, 2.0)
    oscillo_regler_amplitude(osc, 2, 2.0)

    # Générateur : sinus 5Vpp, pas d'offset, et on active la sortie
    print("\n--- Configuration générateur ---")
    gen_configurer_sinus(gen, freq_hz=FREQUENCES[0], amplitude_vpp=5.0, offset_v=0.0)
    gen_sortie(gen, True)

    # ------------------------------------------------------------------
    # Le sweep : on balaie les fréquences, on mesure, on enregistre
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  SWEEP EN FRÉQUENCE + MESURES")
    print("=" * 60)

    csv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), CSV_FICHIER)
    init_csv(csv_path)

    for freq in FREQUENCES:
        print(f"\n--- Fréquence : {freq} Hz ---")

        # On change la fréquence sur le générateur
        gen_configurer_sinus(gen, freq_hz=freq, amplitude_vpp=5.0, offset_v=0.0)

        # L'oscillo s'adapte à la nouvelle fréquence
        oscillo_regler_timebase(osc, freq)

        # On attend que le signal soit bien stable avant de mesurer
        attendre_stable(1.5)

        # Mesures sur CH1 (entrée) et CH2 (sortie du filtre/circuit)
        vpkpk_ch1    = oscillo_mesure_pkpk(osc, 1)
        vpkpk_ch2    = oscillo_mesure_pkpk(osc, 2)
        periode_ch1  = oscillo_mesure_periode(osc, 1)
        freq_mes_ch1 = oscillo_mesure_frequence(osc, 1)

        # Et on sauvegarde tout ça dans le CSV
        ecrire_csv(csv_path, freq, vpkpk_ch1, vpkpk_ch2, periode_ch1, freq_mes_ch1)
        print(f"  -> Ligne enregistrée dans {CSV_FICHIER}")

    # ------------------------------------------------------------------
    # Rangement : on coupe tout et on débranche
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  FIN")
    print("=" * 60)

    gen_sortie(gen, False)  # plus besoin du générateur, on coupe
    oscillo_activer_canaux(osc, canaux_on=[], canaux_off=[1, 2, 3, 4])  # éteint tous les canaux

    print()
    deconnecter(osc, "Oscilloscope")
    deconnecter(gen, "Générateur")

    print(f"\nMesures sauvegardées dans : {csv_path}")
    print("C'est fini !")
