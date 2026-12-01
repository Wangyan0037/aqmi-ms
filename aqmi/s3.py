from contextlib import contextmanager
import os
from typing import Optional

import boto3

from aqmi.utils.common import normalize_relative_path


def create_s3_client(endpoint_url: str, access_key: str, secret_key: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
    )


def get_client(endpoint_url: str, access_key: str, secret_key: str):
    client = create_s3_client(endpoint_url, access_key, secret_key)
    try:
        yield client
    finally:
        client.close()


class S3Client:

    def __init__(self,
                 endpoint_url: str,
                 access_key: str,
                 secret_key: str,
                 bucket_name: str):

        self.endpoint_url = endpoint_url
        self.access_key = access_key
        self.secret_key = secret_key
        self.bucket_name = bucket_name
        self.client_context = contextmanager(get_client)

    def download_folder(self, s3_prefix: str, local_dir: str):
        """
        Download specify s3 directory to local directory

        Args:
            s3_prefix: s3 directory data
            local_dir: local directory
        """
        if os.path.exists(local_dir) is False:
            raise FileExistsError(f"{local_dir} not exists")

        with self.client_context(self.endpoint_url, self.access_key, self.secret_key) as client:
            paginator = client.get_paginator('list_objects_v2')
            pages = paginator.paginate(
                Bucket=self.bucket_name, Prefix=s3_prefix)

            for page in pages:
                if 'Contents' in page:
                    for obj in page['Contents']:
                        s3_key = obj['Key']

                        if s3_key.endswith('/') and obj['Size'] == 0:
                            continue

                        if s3_prefix:
                            relative_path = s3_key[len(s3_prefix):].lstrip('/')
                            if not relative_path:
                                relative_path = os.path.basename(s3_key)
                        else:
                            relative_path = s3_key

                        local_file_path = os.path.join(
                            local_dir, relative_path)

                        local_file_dir = os.path.dirname(local_file_path)
                        if local_file_dir:
                            os.makedirs(local_file_dir, exist_ok=True)

                        client.download_file(
                            self.bucket_name, s3_key, local_file_path)

    def upload_folder(self, local_dir: str, s3_prefix: str = "", exclude_relative_paths=None):
        """
        Upload local directory to s3 directory

        Args:
            local_dir: local directory path
            s3_prefix: s3 directory prefix (optional)
        """
        if not os.path.exists(local_dir):
            raise FileNotFoundError(f"{local_dir} does not exist")

        if not os.path.isdir(local_dir):
            raise NotADirectoryError(f"{local_dir} is not a directory")

        upload_paths = []
        excluded = {normalize_relative_path(path) for path in (exclude_relative_paths or [])}

        with self.client_context(self.endpoint_url, self.access_key, self.secret_key) as client:
            for root, dirs, files in os.walk(local_dir):
                for file in files:
                    local_file_path = os.path.join(root, file)

                    relative_path = os.path.relpath(local_file_path, local_dir)
                    normalized_relative_path = normalize_relative_path(relative_path)

                    if normalized_relative_path in excluded:
                        continue

                    if s3_prefix:
                        s3_key = f"{s3_prefix.rstrip('/')}/{relative_path}"
                    else:
                        s3_key = relative_path

                    s3_key = s3_key.replace('\\', '/')

                    upload_paths.append(s3_key)

                    client.upload_file(
                        local_file_path, self.bucket_name, s3_key)

        return upload_paths

    def upload_file(
        self,
        local_file_path: str,
        s3_key: str,
        *,
        bucket_name: Optional[str] = None,
        extra_args=None,
        transfer_config=None,
    ):
        """
        Upload single file to s3

        Args:
            local_file_path: local file path
            s3_key: s3 object key
        """
        if not os.path.exists(local_file_path):
            raise FileNotFoundError(f"{local_file_path} does not exist")

        if not os.path.isfile(local_file_path):
            raise ValueError(f"{local_file_path} is not a file")

        target_bucket_name = bucket_name or self.bucket_name

        with self.client_context(self.endpoint_url, self.access_key, self.secret_key) as client:
            upload_kwargs = {}
            if extra_args is not None:
                upload_kwargs["ExtraArgs"] = extra_args
            if transfer_config is not None:
                upload_kwargs["Config"] = transfer_config

            client.upload_file(local_file_path, target_bucket_name, s3_key, **upload_kwargs)

        return s3_key

    def exists(self, s3_prefix: str) -> bool:
        """
        Check if s3 prefix exists (has any objects with this prefix)

        Args:
            s3_prefix: s3 prefix to check

        Returns:
            bool: True if prefix has objects, False otherwise
        """
        with self.client_context(self.endpoint_url, self.access_key, self.secret_key) as client:
            response = client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=s3_prefix,
                Delimiter='/',
                MaxKeys=1
            )

            if 'Contents' in response and len(response['Contents']) > 0:
                return True

            if 'CommonPrefixes' in response and len(response['CommonPrefixes']) > 0:
                return True

            return False

    def list_keys(self, s3_prefix: str):
        """List object keys under a prefix."""
        with self.client_context(self.endpoint_url, self.access_key, self.secret_key) as client:
            paginator = client.get_paginator('list_objects_v2')
            pages = paginator.paginate(
                Bucket=self.bucket_name,
                Prefix=s3_prefix,
            )

            keys = []
            for page in pages:
                for obj in page.get("Contents", []):
                    key = obj.get("Key")
                    if key:
                        keys.append(key)
            return keys
