"""Desktop and hosted storage adapter for the private kb-center pipe. No credential discovery."""
import base64
from io import BytesIO



class ClientError(Exception):
    def __init__(self, status):
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}
        super().__init__(f"Object service HTTP {status}")


class Client:
    def __init__(self, options, credentials):
        self.settings = dict(
            key_id=credentials["aws_access_key_id"],
            secret=credentials["aws_secret_access_key"],
            bucket=options.bucket,
            region=options.oss_region or options.s3_region,
            internal=options.oss_internal,
            endpoint=options.endpoint,
        )
        if bool(options.oss_region) == bool(options.endpoint):
            raise ValueError("Invalid storage profile")

    def request(self, bucket, **action):
        if bucket != self.settings["bucket"]:
            raise ValueError("Bucket changed")
        import native

        result = native.storage.call("object", store=self.settings, action=action)
        if "status" in result:
            raise ClientError(result["status"])
        return result

    def list_objects_v2(self, *, Bucket, Prefix, MaxKeys, ContinuationToken=None):
        return self.request(Bucket, list=dict(prefix=Prefix, max=MaxKeys, token=ContinuationToken))

    def head_object(self, *, Bucket, Key):
        return self.request(Bucket, head=Key)

    def get_object(self, *, Bucket, Key):
        item = self.request(Bucket, get=Key)
        item["Body"] = BytesIO(base64.b64decode(item["Body"], validate=True))
        return item

    def put_object(self, *, Bucket, Key, Body, Metadata, IfNoneMatch=None):
        if Metadata != {"sha256": Key.rsplit("/", 1)[-1]} or IfNoneMatch not in (None, "*"):
            raise ValueError("Invalid immutable object")
        return self.request(Bucket, put=dict(key=Key, data=base64.b64encode(Body).decode("ascii")))
