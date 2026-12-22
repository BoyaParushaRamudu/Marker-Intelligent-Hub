import os
from pathlib import Path
import sqlite3
import boto3
from botocore.exceptions import BotoCoreError, ClientError

S3_BUCKET = os.getenv("MARKETPULSE_S3_BUCKET", "market-indicator-hub-data")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
DDB_TABLE = os.getenv("MARKETPULSE_DDB_TABLE", "MarketPulseIndicators")

DB_PATH = Path("db/local_metrics.db")
UPLOAD_DIRS = [Path("data/raw"), Path("data/cleaned"), Path("data/briefs")]


def sync_to_s3(bucket_name: str = S3_BUCKET, region: str = AWS_REGION):
  s3 = boto3.client("s3", region_name=region)
  uploaded = 0
  for folder in UPLOAD_DIRS:
    if not folder.exists():
      continue
    for file_path in folder.rglob("*"):
      if file_path.is_file():
        s3_key = str(file_path).replace("\\", "/")
        s3.upload_file(str(file_path), bucket_name, s3_key)
        print(f"[S3 OK] Uploaded {file_path} -> s3://{bucket_name}/{s3_key}")
        uploaded += 1
  return uploaded


def sync_indicators_to_dynamodb(table_name: str = DDB_TABLE, region: str = AWS_REGION):
  dynamodb = boto3.resource("dynamodb", region_name=region)
  table = dynamodb.Table(table_name)

  conn = sqlite3.connect(DB_PATH)
  conn.row_factory = sqlite3.Row
  rows = conn.execute("SELECT * FROM indicators").fetchall()
  conn.close()

  synced = 0
  for row in rows:
    item = {k: str(v) for k, v in dict(row).items()}
    table.put_item(Item=item)
    print(f"[DDB OK] Synced indicator {item['indicator_id']} -> {table_name}")
    synced += 1
  return synced


if __name__ == "__main__":
  try:
    s3_count = sync_to_s3()
    ddb_count = sync_indicators_to_dynamodb()
    print(f"Cloud sync complete: {s3_count} files -> S3, {ddb_count} items -> DynamoDB.")
  except (BotoCoreError, ClientError) as exc:
    print(f"[AWS ERROR] Check IAM credentials, bucket name, and table name:\n{exc}")