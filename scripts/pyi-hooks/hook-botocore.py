"""The desktop adapter signs S3 requests with explicit credentials only."""
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files(
    "botocore",
    includes=["cacert.pem", "data/*.json", "data/s3/**/*", "data/sts/**/*"],
)
