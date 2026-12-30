# Add a setting

A setting is a field with a type, a default and a description in `src/wallet_assistant/config/settings.py`. Files, environment variables, secrets, checks and the documentation follow from that.

```python
class ReportSettings(BaseModel):
    """Reports for the finance team."""

    url: str | None = Field(default=None, description="Address of the report service; empty switches it off")
    token: SecretStr | None = Field(default=None, description="A reference such as env:REPORT_TOKEN")
    timeout: float = Field(default=10, gt=0, description="Seconds for one request")


class Settings(BaseSettings):
    ...
    reports: ReportSettings = ReportSettings()
```

```mermaid
flowchart LR
  d[Default] --> f[deploy/config.yaml] --> e["REPORTS__TIMEOUT=30"] --> s[Settings.reports] --> b[bootstrap.py gives it<br/>to the class that needs it]
```

- **Use it** where the parts are put together, in `src/wallet_assistant/bootstrap.py`, and pass the section on: `Reports(settings.reports)`. In a tool it is `box.settings.reports`. A class that reads the settings itself cannot be tested with other values.
- **A secret** has the type `SecretStr`. Then `env:NAME` and `file:/path` and the references to your [secret store](../configuration.md#references-to-secrets) work, and it is masked wherever the configuration is shown.
- **A limit** belongs into the field: `gt=0`, `le=100`, a `Literal` for a choice. A wrong value then stops the start with the name of the field.
- **What must not happen in production** goes into `check_production` in the same file.
- **Something that is on or off** is a field of `Features`.

Then write the tables again, or `tests/unit/test_docs.py` fails:

```sh
python docs/tables.py
```

A value that differs between agents is no setting but a field of `AgentConfig` in `src/wallet_assistant/agent_runtime/config.py`, see [build-a-custom-harness.md](build-a-custom-harness.md).
