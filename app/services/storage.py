import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from app.core.config import settings


class ObjectStorage:
    def __init__(self) -> None:
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            region_name=settings.S3_REGION,
        )
        self.bucket = settings.S3_BUCKET
        self._bucket_checked = False

    def _ensure_bucket(self) -> None:
        if self._bucket_checked:
            return
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)
        self._bucket_checked = True

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self._ensure_bucket()
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, key: str) -> bytes:
        self._ensure_bucket()
        resp = self.client.get_object(Bucket=self.bucket, Key=key)
        return resp["Body"].read()

    def delete_prefix(self, prefix: str) -> None:
        self._ensure_bucket()
        resp = self.client.list_objects_v2(Bucket=self.bucket, Prefix=prefix)
        objs = [{"Key": o["Key"]} for o in resp.get("Contents", [])]
        if objs:
            self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})


storage = ObjectStorage()