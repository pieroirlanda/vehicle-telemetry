"""
Ingest Lambda: triggered by the IoT rule for every telemetry message.
1. Saves the message to DynamoDB (auto-deletes after TTL_DAYS).
2. Checks alert thresholds and emails you through SNS only when an
   alert turns on or off (not on every message).

Environment variables:
    TABLE_NAME       = VehicleTelemetry
    ALERT_TOPIC_ARN  = arn:aws:sns:us-east-1:<account-id>:vehicle-alerts   (optional)
"""
import json
import os
import time
from decimal import Decimal

import boto3

TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
SNS = boto3.client("sns")
TOPIC_ARN = os.environ.get("ALERT_TOPIC_ARN")

TTL_DAYS = 7

# Hysteresis: alert turns ON below "trip", turns OFF only above "clear".
# Without this, fading near the threshold would spam your inbox.
LINK_MARGIN_TRIP_DB, LINK_MARGIN_CLEAR_DB = 10.0, 13.0
BATTERY_TRIP_V, BATTERY_CLEAR_V = 14.0, 14.4


def below_with_hysteresis(active, value, trip, clear):
    return value < clear if active else value < trip


def lambda_handler(event, context):
    # The IoT rule passes the JSON payload (plus device_id) as the event.
    # DynamoDB needs Decimal instead of float.
    item = json.loads(json.dumps(event), parse_float=Decimal)
    device = item["device_id"]
    item["expires_at"] = int(time.time()) + TTL_DAYS * 86400
    TABLE.put_item(Item=item)

    # The row with ts = 0 holds this device's current alert state.
    state = TABLE.get_item(Key={"device_id": device, "ts": 0}).get("Item", {})
    alerts = {
        "link_weak": below_with_hysteresis(bool(state.get("link_weak")), float(item["link_margin_db"]),
                                           LINK_MARGIN_TRIP_DB, LINK_MARGIN_CLEAR_DB),
        "battery_low": below_with_hysteresis(bool(state.get("battery_low")), float(item["battery_v"]),
                                             BATTERY_TRIP_V, BATTERY_CLEAR_V),
    }
    changed = [k for k, v in alerts.items() if bool(state.get(k, False)) != v]

    if changed:
        TABLE.put_item(Item={"device_id": device, "ts": 0, **alerts})
        if TOPIC_ARN:
            lines = [f"{k}: {'ACTIVE' if alerts[k] else 'cleared'}" for k in changed]
            lines += ["",
                      f"seq {item['seq']}",
                      f"distance {item['distance_m']} m",
                      f"RSSI {item['rssi_dbm']} dBm (margin {item['link_margin_db']} dB)",
                      f"battery {item['battery_v']} V"]
            SNS.publish(TopicArn=TOPIC_ARN,
                        Subject=f"[{device}] telemetry alert",
                        Message="\n".join(lines))

    return {"ok": True, "changed": changed}
