"""
API Lambda (behind a Lambda Function URL): returns the latest telemetry
for the dashboard.

GET <function-url>?device=vehicle-01&limit=300

Environment variables:
    TABLE_NAME = VehicleTelemetry
"""
import json
import os
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])


def to_native(o):
    """DynamoDB returns Decimal; JSON wants float."""
    if isinstance(o, list):
        return [to_native(x) for x in o]
    if isinstance(o, dict):
        return {k: to_native(v) for k, v in o.items()}
    if isinstance(o, Decimal):
        return float(o)
    return o


def lambda_handler(event, context):
    qs = event.get("queryStringParameters") or {}
    device = qs.get("device", "vehicle-01")
    limit = max(1, min(int(qs.get("limit", 300)), 1000))

    resp = TABLE.query(
        KeyConditionExpression=Key("device_id").eq(device) & Key("ts").gt(0),
        ScanIndexForward=False,  # newest first
        Limit=limit,
    )
    items = to_native(resp["Items"])
    items.reverse()  # oldest -> newest for charts

    state = TABLE.get_item(Key={"device_id": device, "ts": 0}).get("Item", {})
    alerts = {"link_weak": bool(state.get("link_weak")), "battery_low": bool(state.get("battery_low"))}

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"device": device, "alerts": alerts, "items": items}),
    }
