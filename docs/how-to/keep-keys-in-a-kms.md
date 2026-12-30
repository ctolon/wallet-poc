# Keep keys in a KMS or a database

By default the key that encrypts conversations is `security.encryption_key`, a value in your secrets. Instead the application can make its keys itself, store them locked, and change them without anybody touching a file. What locks them can be a KMS, so that nobody who has a dump of the database and the configuration can read anything.

```mermaid
flowchart LR
  subgraph once [At the start, and for a new key]
    store[(Stored keys,<br/>locked)] --> kms{{KMS or<br/>encryption_key}} --> mem[Open keys,<br/>only in memory]
  end
  subgraph always [For every value]
    text[Text] --> aes[AES-256-GCM] --> data[(Database, files:<br/>name of the key + data)]
  end
  mem --> aes
```

The KMS never sees data and is not asked for single values. If it is away, running processes go on; one that starts stops with an error that says why. Nothing is ever stored unencrypted instead.

## Switch it on

```yaml
security:
  encryption_key: file:/run/secrets/encryption_key
  keys:
    store: database
    wrap: aws
    wrap_key: alias/wallet_assistant
```

| `store` | Where the locked keys are |
|---|---|
| `config` | Nowhere: the keys are `encryption_key` and `old_encryption_keys` themselves. The default |
| `database` | The table `encryption_keys` of the application, PostgreSQL or SQLite |
| `mongodb` | The collection `security.keys.collection` at `security.keys.url`, for keys that should not be in the same backup as the data |

| `wrap` | `wrap_key` | The application needs |
|---|---|---|
| `config` | | `security.encryption_key` |
| `aws` | Id, ARN or alias of a symmetric key | `kms:Encrypt`, `kms:Decrypt`. Region from `aws_secrets.region`, credentials from the usual AWS places |
| `azure` | Name of an RSA key in the vault of `azure_secrets.url`, or its whole address | The key permissions get, wrap key, unwrap key |
| `gcp` | `projects/…/locations/…/keyRings/…/cryptoKeys/…` | The role Cloud KMS CryptoKey Encrypter/Decrypter |
| `vault` | Name of a key in the transit engine, mounted at `vault.transit_mount` | `update` on `transit/encrypt/NAME` and `transit/decrypt/NAME` |

The first process makes the first key. If several start at once, one of them makes it and the others use it.

**With data that is already there** leave `encryption_key` in place. It goes on encrypting for `activate_after_seconds` (300), in which all processes with the old settings must have been replaced; choose a longer time for a slow rollout. Then run `wallet-assistant-admin rotate-key`, which encrypts everything with the stored key. After that, `encryption_key` can go, unless `wrap` is `config`. Keep it for older backups.

There is no way back to `store: config`: the stored keys are not shown to anybody.

## Change the key

```sh
wallet-assistant-admin keys --new     # prints from when on it is used
wallet-assistant-admin rotate-key     # after that moment
wallet-assistant-admin keys           # which key encrypts, which ones only open
```

Nothing has to be started again. Every process looks for new keys each `refresh_seconds`, so it has the key before the first one uses it.

## Change what locks the keys

Write the new `wrap` and `wrap_key` into the settings, leave the old access in place, and run `wallet-assistant-admin keys --rewrap`. Each stored key remembers what locked it, so running processes are not disturbed. When you replace `encryption_key` with `wrap: config`, put the old one into `old_encryption_keys` until then. The data itself is not touched.

A KMS that changes its key by itself, as AWS and Google can every year, needs nothing from you: it still opens what the older version locked. `--rewrap` moves the stored keys to the newest version.

## Back up

A backup needs three things: the data, the stored keys, and the key in the KMS. With `store: database` the first two are one dump. Protect the KMS key against deletion; without it every backup is lost.

## Add another KMS or store

A KMS is a class with two methods in `src/wallet_assistant/adapters/keys/wrappers.py`:

```python
class MyHsm:
    def __init__(self, s: Settings, key: str) -> None:
        self._client, self._key = connect(s), key

    def wrap(self, key: bytes) -> tuple[str, str]:
        return self._client.encrypt(self._key, key), self._key

    def unwrap(self, wrapped: str) -> bytes:
        return self._client.decrypt(self._key, wrapped)
```

Add it to `WRAPPERS`, together with the extra in `pyproject.toml` that has its package, and its name to `wrap` in `KeySettings`. The second value that `wrap` returns is stored with the key and is what `key` is when it is opened again, so return the version when opening needs it.

A store keeps the contract of `KeyStore` in `src/wallet_assistant/application/ports/__init__.py` and stands in the registry under `keys`. `add` must refuse a number that is taken, also when two processes ask at the same moment. `tests/contract/test_keys.py` shows how to test both.
