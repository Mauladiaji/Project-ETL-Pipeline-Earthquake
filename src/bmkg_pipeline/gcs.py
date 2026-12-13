"""The raw zone in Cloud Storage: write once, list and read. Same layout as the local folder.

Google libraries are imported inside the functions, so a local PostgreSQL run does not need them.
Errors surface as OSError, like file errors, so callers treat both raw zones the same way.
"""


def is_gcs(location) -> bool:
    return str(location).startswith("gs://")


def split_uri(uri: str) -> tuple[str, str]:
    """"gs://bucket/some/prefix" -> ("bucket", "some/prefix/"); the prefix may be empty."""
    bucket, _, prefix = str(uri).removeprefix("gs://").partition("/")
    prefix = prefix.strip("/")
    return bucket, f"{prefix}/" if prefix else ""


def _client():
    from google.cloud import storage

    return storage.Client()


def upload_new(raw_uri: str, name: str, text: str) -> str:
    """Create gs://<bucket>/<prefix><name> and return its URI; never replace an existing object."""
    from google.api_core import exceptions
    from google.auth.exceptions import GoogleAuthError

    bucket, prefix = split_uri(raw_uri)
    uri = f"gs://{bucket}/{prefix}{name}"
    try:
        blob = _client().bucket(bucket).blob(prefix + name)
        # if_generation_match=0 means "only if the object does not exist yet" (like file mode "x").
        blob.upload_from_string(text, content_type="application/json", if_generation_match=0)
    except exceptions.PreconditionFailed as exc:
        raise FileExistsError(f"Raw object already exists: {uri}") from exc
    except (exceptions.GoogleAPIError, GoogleAuthError) as exc:
        raise OSError(f"Could not write {uri}: {exc}") from exc
    return uri


class GcsObject:
    """One raw object, readable like a local file."""

    def __init__(self, bucket: str, blob):
        self.uri = f"gs://{bucket}/{blob.name}"
        self._blob = blob

    def read_text(self, encoding: str = "utf-8") -> str:
        from google.api_core import exceptions

        try:
            return self._blob.download_as_bytes().decode(encoding)
        except exceptions.GoogleAPIError as exc:
            raise OSError(f"Could not read {self.uri}: {exc}") from exc

    def __str__(self) -> str:
        return self.uri


def list_objects(raw_uri: str) -> list[tuple[str, GcsObject]]:
    """Return (name relative to raw_uri, object) for every object below raw_uri."""
    from google.api_core import exceptions
    from google.auth.exceptions import GoogleAuthError

    bucket, prefix = split_uri(raw_uri)
    try:
        blobs = list(_client().list_blobs(bucket, prefix=prefix))
    except (exceptions.GoogleAPIError, GoogleAuthError) as exc:
        raise OSError(f"Could not list {raw_uri}: {exc}") from exc
    return [(blob.name.removeprefix(prefix), GcsObject(bucket, blob)) for blob in blobs]
