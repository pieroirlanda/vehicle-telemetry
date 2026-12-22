# Vehicle Telemetry Pipeline

Serverless AWS telemetry pipeline for a simulated autonomous vehicle. A Python simulator streams GPS, battery, and RF link data over MQTT/TLS to AWS IoT Core, where Lambda stores it in DynamoDB and sends email alerts through SNS. A live web dashboard shows position, signal strength, the measured path loss curve, and packet loss. The radio link is modeled at 915 MHz with log-distance path loss and random fading, so packets drop out realistically as the vehicle drives out of range.

## Screenshots

### Dashboard
![Dashboard](docs/images/dashboard.png)

### Alert Email
![Alert email](docs/images/alert-email.png)

## Architecture

```text
simulator.py ──MQTT/TLS (X.509)──> AWS IoT Core ──rule──> Lambda (ingest) ──> DynamoDB
                                                               │                  │
                                                               └──> SNS email     └──> Lambda (API, Function URL) ──> dashboard.html
```

- **IoT Core** authenticates the simulator with an X.509 certificate and a policy scoped to one client ID and one topic (`vehicles/<id>/telemetry`).
- **Ingest Lambda** writes each message to DynamoDB with a 7-day TTL and checks alert thresholds.
- **API Lambda** serves the latest readings to the dashboard through a Lambda Function URL.
- **IAM** roles are least-privilege: each Lambda can only touch the table and topic it needs.

## RF Link Model

Received power is calculated from a link budget with the log-distance path loss model and log-normal shadowing:

$$
\text{RSSI} = P_t + G_t + G_r - \left[\text{FSPL}(d_0) + 10\,n\log_{10}\frac{d}{d_0} + X_\sigma\right]
$$

| Parameter | Value |
|---|---|
| Frequency | 915 MHz (ISM) |
| Transmit power $P_t$ | 20 dBm |
| Antenna gains $G_t$, $G_r$ | 2.15 dBi (dipoles) |
| Path loss exponent $n$ | 2.7 |
| Shadowing $\sigma$ | 4 dB |
| Receiver sensitivity | −110 dBm |

Packet delivery follows a soft cliff around the sensitivity limit (about 50% delivery right at −110 dBm), so the link degrades gradually instead of cutting off at an exact distance. With these values the link drops out at about 6.3 km. All parameters are at the top of `simulator.py`.

## Alerts

Alerts use hysteresis so fading near a threshold doesn't flood your inbox. Each alert emails once when it turns on and once when it clears.

| Alert | Turns on | Clears |
|---|---|---|
| `link_weak` | Link margin < 10 dB | Link margin > 13 dB |
| `battery_low` | Battery < 14.0 V | Battery > 14.4 V |

## Layout

```text
simulator.py              # Vehicle + RF link simulator, publishes to IoT Core (or --dry-run)
lambda_ingest.py          # IoT rule target: store in DynamoDB, send SNS alerts
lambda_api.py             # Function URL: returns latest telemetry as JSON
dashboard.html            # Live dashboard (Leaflet map + Chart.js)
iot-policy.json           # IoT Core device policy
ingest-role-policy.json   # IAM policy for the ingest Lambda
api-role-policy.json      # IAM policy for the API Lambda
docs/images/              # Screenshots
```

## Setup

### Run Locally (No AWS)

```powershell
pip install paho-mqtt
python simulator.py --dry-run
```

### AWS

Create everything in the same region. The policy files use `us-east-1` and `ACCOUNT_ID` as placeholders, so replace both with your own.

1. **IoT Core:** create a thing named `vehicle-01` with an auto-generated certificate. Save the certificate, private key, and Amazon Root CA 1 to `certs/` as `device.pem.crt`, `private.pem.key`, and `AmazonRootCA1.pem` (never commit this folder; `.gitignore` excludes it). Create a policy from `iot-policy.json` and attach it to the certificate.
2. **DynamoDB:** create a table `VehicleTelemetry` with partition key `device_id` (String) and sort key `ts` (Number), on-demand capacity. Turn on TTL with the attribute `expires_at`.
3. **SNS:** create a standard topic `vehicle-alerts` and subscribe your email.
4. **Ingest Lambda:** create a Python function from `lambda_ingest.py`. Set `TABLE_NAME=VehicleTelemetry` and `ALERT_TOPIC_ARN=<your topic ARN>`, and add `ingest-role-policy.json` as an inline policy on its role.
5. **IoT rule:** create a rule with `SELECT *, topic(2) AS device_id FROM 'vehicles/+/telemetry'` and the ingest Lambda as its action.
6. **API Lambda:** create a Python function from `lambda_api.py`. Set `TABLE_NAME=VehicleTelemetry` and add `api-role-policy.json` to its role. Create a Function URL with auth type `NONE` and CORS allowing origin `*`.

### Run

```powershell
pip install paho-mqtt
python simulator.py --endpoint <your-endpoint>-ats.iot.<region>.amazonaws.com
```

Open `dashboard.html`, paste in the Function URL, and click **Connect**. If the map doesn't load from a local file, serve the folder with `python -m http.server 8000` and open `http://localhost:8000/dashboard.html`.

