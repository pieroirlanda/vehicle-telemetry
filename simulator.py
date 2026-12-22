#!/usr/bin/env python3
"""
Autonomous vehicle telemetry simulator -> AWS IoT Core (MQTT over TLS).

Fakes a vehicle driving away from a ground station and back, with a
realistic-ish radio link: log-distance path loss + random fading.
Packets that arrive too weak for the radio get dropped, like a real link.

Quick test with no AWS at all:
    python simulator.py --dry-run

Real run (after the AWS setup):
    python simulator.py --endpoint abc123-ats.iot.us-east-1.amazonaws.com
"""
import argparse
import json
import math
import random
import time

# ---------------- RF link budget (edit these) ----------------
FREQ_HZ = 915e6           # 915 MHz ISM-band telemetry radio
TX_POWER_DBM = 20.0       # 100 mW
TX_GAIN_DBI = 2.15        # dipole on the vehicle
RX_GAIN_DBI = 2.15        # dipole on the ground station
PATH_LOSS_EXP = 2.7       # n: 2.0 = free space, ~2.7-3.5 = outdoors with clutter
SHADOW_SIGMA_DB = 4.0     # random fading (log-normal shadowing), dB
SENSITIVITY_DBM = -110.0  # weakest signal the radio can decode
D0_M = 1.0                # reference distance for the path loss model

# ---------------- Vehicle / mission (edit these) ----------------
GS_LAT, GS_LON = 28.6000, -81.2000  # ground station location (put yours here)
MAX_RANGE_M = 8000.0      # furthest the vehicle goes from the ground station
LOOP_PERIOD_S = 600.0     # seconds for one out-and-back trip
BATTERY_AH = 10.0         # 4S LiPo capacity
TIME_WARP = 10.0          # drains the battery 10x faster so you see alerts sooner


def fspl_db(d_m, f_hz):
    """Free-space path loss in dB (d in meters, f in Hz)."""
    return 20 * math.log10(d_m) + 20 * math.log10(f_hz) - 147.55


def rssi_dbm(d_m):
    """Received power from the log-distance path loss model."""
    d_m = max(d_m, D0_M)
    path_loss = (fspl_db(D0_M, FREQ_HZ)
                 + 10 * PATH_LOSS_EXP * math.log10(d_m / D0_M)
                 + random.gauss(0, SHADOW_SIGMA_DB))
    return TX_POWER_DBM + TX_GAIN_DBI + RX_GAIN_DBI - path_loss


def packet_received(rssi):
    """Soft cliff: ~50% delivery right at sensitivity, ~0% a few dB below, ~100% a few dB above."""
    margin = rssi - SENSITIVITY_DBM
    p = 1 / (1 + math.exp(-1.5 * margin))
    return random.random() < p


def offset_latlon(lat, lon, dist_m, bearing_deg):
    """Move dist_m along a bearing. Flat-earth approximation, fine for a few km."""
    b = math.radians(bearing_deg)
    dlat = dist_m * math.cos(b) / 111_320
    dlon = dist_m * math.sin(b) / (111_320 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def main():
    ap = argparse.ArgumentParser(description="Fake autonomous vehicle telemetry")
    ap.add_argument("--endpoint", help="IoT Core device data endpoint (…-ats.iot.<region>.amazonaws.com)")
    ap.add_argument("--cert", default="certs/device.pem.crt")
    ap.add_argument("--key", default="certs/private.pem.key")
    ap.add_argument("--ca", default="certs/AmazonRootCA1.pem")
    ap.add_argument("--device-id", default="vehicle-01")
    ap.add_argument("--rate", type=float, default=1.0, help="messages per second")
    ap.add_argument("--dry-run", action="store_true", help="print only, don't connect to AWS")
    args = ap.parse_args()

    topic = f"vehicles/{args.device_id}/telemetry"
    client = None
    if not args.dry_run:
        if not args.endpoint:
            ap.error("--endpoint is required unless you use --dry-run")
        import paho.mqtt.client as mqtt
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=args.device_id)
        client.tls_set(ca_certs=args.ca, certfile=args.cert, keyfile=args.key)
        client.on_connect = lambda c, u, flags, rc, props: print(f"[mqtt] connected: {rc}")
        client.on_disconnect = lambda c, u, flags, rc, props: print(f"[mqtt] disconnected: {rc}")
        client.connect(args.endpoint, 8883, keepalive=60)
        client.loop_start()

    dt = 1.0 / args.rate
    t0 = time.time()
    soc = 1.0          # battery state of charge, 0..1
    prev_dist = 0.0
    seq = 0
    sent = dropped = 0

    try:
        while True:
            t = time.time() - t0

            # --- motion: out to MAX_RANGE_M and back, with some wandering ---
            dist = MAX_RANGE_M * 0.5 * (1 - math.cos(2 * math.pi * t / LOOP_PERIOD_S))
            bearing = 45 + 30 * math.sin(2 * math.pi * t / (0.7 * LOOP_PERIOD_S))
            lat, lon = offset_latlon(GS_LAT, GS_LON, dist, bearing)
            speed = abs(dist - prev_dist) / dt
            heading = bearing if dist >= prev_dist else (bearing + 180) % 360
            prev_dist = dist

            # --- power: current rises with speed, voltage sags under load ---
            current = max(0.5, 4.0 + 0.15 * speed + random.gauss(0, 0.5))
            soc -= current * dt / 3600 / BATTERY_AH * TIME_WARP
            if soc <= 0.05:
                print("[sim] battery swapped")
                soc = 1.0
            battery_v = 13.2 + 3.6 * soc - 0.02 * current   # 4S: 3.3-4.2 V per cell

            # --- radio link ---
            rssi = rssi_dbm(dist)
            margin = rssi - SENSITIVITY_DBM

            seq += 1  # counts every packet sent, so gaps = lost packets
            msg = {
                "ts": int(time.time() * 1000),
                "seq": seq,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "gs_lat": GS_LAT,
                "gs_lon": GS_LON,
                "speed_mps": round(speed, 2),
                "heading_deg": round(heading, 1),
                "distance_m": round(dist, 1),
                "battery_v": round(battery_v, 2),
                "current_a": round(current, 2),
                "soc": round(soc, 3),
                "rssi_dbm": round(rssi, 1),
                "link_margin_db": round(margin, 1),
            }

            if packet_received(rssi):
                sent += 1
                if client:
                    client.publish(topic, json.dumps(msg), qos=1)
                status = "SENT"
            else:
                dropped += 1
                status = "DROP"

            loss = 100 * dropped / (sent + dropped)
            print(f"{status} #{seq:5d}  d={dist:6.0f} m  RSSI={rssi:6.1f} dBm  "
                  f"margin={margin:5.1f} dB  V={battery_v:5.2f}  loss={loss:4.1f}%")
            time.sleep(dt)
    except KeyboardInterrupt:
        print(f"\nstopped. sent={sent} dropped={dropped}")
    finally:
        if client:
            client.loop_stop()
            client.disconnect()


if __name__ == "__main__":
    main()
