"""Object storage against real servers."""

from __future__ import annotations

import os
from contextlib import nullcontext
from typing import Any

import pytest

from tests.contract.containers import http_service
from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import new_id

pytestmark = [pytest.mark.contract, pytest.mark.timeout(180)]


def minio() -> Any:
    env = {"MINIO_ROOT_USER": "access", "MINIO_ROOT_PASSWORD": "secret123", "MINIO_REGION": "eu-central-1"}
    image = "pgsty/minio:RELEASE.2026-08-04T00-00-00Z"
    return http_service(
        image, 9000, "/minio/health/live", env=env, command="server /data", tmpfs=("/data", "size=1g")
    )


def ceph() -> Any:
    if url := os.environ.get("TEST_CEPH_URL"):
        return nullcontext(url)
    env = {
        "MON_IP": "127.0.0.1", "CEPH_PUBLIC_NETWORK": "0.0.0.0/0", "CEPH_DEMO_UID": "demo", "CEPH_DEMO_ACCESS_KEY": "access", "CEPH_DEMO_SECRET_KEY": "secret123",
        "RGW_NAME": "localhost", "DEMO_DAEMONS": "mon,mgr,osd,rgw",
    }  # fmt: skip
    return http_service(
        "quay.io/ceph/demo:latest-squid", 8080, "/", env=env, seconds=150, tmpfs=("/var/lib/ceph", "size=8g")
    )  # its monitor stops when the host disk is nearly full


def azurite() -> Any:
    if url := os.environ.get("TEST_AZURITE_URL"):
        return nullcontext(url)
    return http_service(
        "mcr.microsoft.com/azure-storage/azurite:3.37.0",
        10000,
        "/",
        below=500,
        command="azurite-blob --blobHost 0.0.0.0 --skipApiVersionCheck",
    )


def fake_gcs() -> Any:
    return http_service(
        "fsouza/fake-gcs-server:1.56.1",
        4443,
        "/storage/v1/b",
        command="-scheme http -port 4443 -backend memory",
    )


def options(backend: str, url: str, path: str) -> dict[str, Any]:
    if backend in ("s3", "ceph"):
        region = "eu-central-1" if backend == "s3" else "us-east-1"
        keys = {"access_key": "access", "secret_key": "secret123"}
        return {"endpoint_url": url, "bucket": "wallet-assistant-test", "region": region, **keys}
    if backend == "azure_blob":  # the public key of the emulator
        key = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
        name = "devstoreaccount1"
        endpoint = (
            f"DefaultEndpointsProtocol=http;AccountName={name};AccountKey={key};BlobEndpoint={url}/{name};"
        )
        return {"connection_string": endpoint, "bucket": "wallet-assistant-test"}
    if backend == "gcs":
        return {"endpoint_url": url, "bucket": "wallet-assistant-test"}
    return {"path": path}


SERVERS = list(ADAPTERS["storage"])
SERVERS.append("ceph")


@pytest.fixture(scope="module", params=SERVERS)
async def storage(request: Any, tmp_path_factory: Any) -> Any:
    server = {"s3": minio, "ceph": ceph, "azure_blob": azurite, "gcs": fake_gcs}.get(
        request.param, lambda: nullcontext("")
    )
    backend = "s3" if request.param == "ceph" else request.param
    with server() as url:
        path = str(tmp_path_factory.mktemp("files"))
        for _ in range(2):  # the second start finds the bucket
            s = load("storage", backend)(
                StorageSettings(backend=backend, **options(request.param, url, path))
            )
            await s.start()
        yield s
        await s.close()


async def test_objects_round_trip(storage: Any) -> None:
    key, data = f"files/{new_id()}", os.urandom(300_000)
    await storage.put(key, b"old", "text/plain")
    await storage.put(key, data, "application/octet-stream")
    assert await storage.get(key) == data
    await storage.delete(key)
    await storage.delete(key)  # deleting twice is fine
    with pytest.raises(NotFound):
        await storage.get(key)
    await storage.ping()


async def test_filesystem_keys_cannot_escape(tmp_path: Any) -> None:
    s = load("storage", "filesystem")(StorageSettings(path=str(tmp_path / "root")))
    await s.start()
    for key in ("../x", "/etc/passwd", "a/../../x", ""):
        with pytest.raises(ValueError):
            await s.put(key, b"x", "text/plain")


async def test_skills_are_read_from_a_bucket(tmp_path: Any) -> None:
    boto3 = pytest.importorskip("boto3")

    from wallet_assistant.adapters.skills.library import SkillLibrary
    from wallet_assistant.adapters.skills.sources import S3Source
    from wallet_assistant.config.settings import SkillSourceSettings

    text = b"---\nname: from-bucket\ndescription: Use it for buckets.\n---\n\nSay hello.\n"
    with minio() as url:
        keys = {"aws_access_key_id": "access", "aws_secret_access_key": "secret123"}
        s3 = boto3.client("s3", endpoint_url=url, region_name="eu-central-1", **keys)
        s3.create_bucket(Bucket="skills", CreateBucketConfiguration={"LocationConstraint": "eu-central-1"})
        s3.put_object(Bucket="skills", Key="team/from-bucket/SKILL.md", Body=text)
        s3.put_object(Bucket="skills", Key="team/from-bucket/scripts/a.py", Body=b"print(1)")
        s3.put_object(Bucket="skills", Key="other/x/SKILL.md", Body=text)
        source = SkillSourceSettings.model_validate(
            {
                "type": "s3",
                "bucket": "skills",
                "path": "team",
                "url": url,
                "region": "eu-central-1",
                "access_key": "access",
                "secret_key": "secret123",
            }
        )
        found = S3Source(source, 10, 2**20)
        before = await found.version()
        assert sorted(await found.files()) == ["from-bucket/SKILL.md", "from-bucket/scripts/a.py"]
        library = SkillLibrary([found], 0, 2**20)
        await library.start()
        assert (
            "from-bucket" in library.names
            and (library.path("from-bucket") / "scripts/a.py").read_text() == "print(1)"
        )
        await library.close()
        s3.put_object(Bucket="skills", Key="team/from-bucket/SKILL.md", Body=text + b"More.")
        assert await found.version() != before
