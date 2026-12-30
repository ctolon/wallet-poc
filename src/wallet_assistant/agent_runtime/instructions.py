"""What an agent is told that does not depend on the conversation: its prompt, shared snippets, the ground rules, its skills.

Prompts are Jinja templates: `{{ date }}`, `{% if company %}` and `{% include "tone" %}`, filled in for every request.
Their versions are those of the agent: PATCH makes a new one, rollback goes back. What changes with the user or the question
belongs in a context source instead.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from zoneinfo import ZoneInfo

from jinja2 import DictLoader, StrictUndefined, Template, TemplateError, meta
from jinja2.sandbox import ImmutableSandboxedEnvironment

from wallet_assistant.config.settings import AgentSettings
from wallet_assistant.domain.errors import ValidationFailed

BUILT_IN = ("date", "user_id")


class Instructions:
    def __init__(self, settings: AgentSettings) -> None:
        self._s = settings
        # Administrators write prompts through the API, so templates must not reach Python. Values are never templates themselves.
        self._jinja = ImmutableSandboxedEnvironment(
            loader=DictLoader(settings.snippets),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._compiled: OrderedDict[str, Template] = OrderedDict()
        for text in (settings.ground_rules, *settings.snippets.values()):
            self.check(text)

    def compose(self, prompt: str, *more: str) -> str:
        """The agent's own prompt, then the ground rules, then notes such as where its skills are. Still a template."""
        return "\n\n".join([prompt, self._s.ground_rules, *(m for m in more if m)])

    @staticmethod
    def is_template(text: str) -> bool:
        return any(mark in text for mark in ("{{", "{%", "{#"))

    def check(self, text: str) -> None:
        known = {*BUILT_IN, *self._s.variables}
        try:
            tree = self._jinja.parse(text)
            unknown = meta.find_undeclared_variables(tree) - known - set(self._jinja.globals)
            missing = {str(x) for x in meta.find_referenced_templates(tree)} - set(self._s.snippets)
        except TemplateError as e:
            raise ValidationFailed(f"the prompt is not a valid template: {e}") from None
        if unknown:
            raise ValidationFailed(
                f"unknown prompt variables: {', '.join(sorted(unknown))}", available=sorted(known)
            )
        if missing:
            raise ValidationFailed(
                f"unknown prompt snippets: {', '.join(sorted(missing))}", available=sorted(self._s.snippets)
            )

    def render(self, text: str, user_id: str) -> str:
        if text not in self._compiled:
            self._compiled[text] = self._jinja.from_string(text)
            while len(self._compiled) > 256:
                self._compiled.popitem(last=False)
        # Only the date and not the time: providers cache the start of a request while it stays the same.
        return self._compiled[text].render(
            {
                **self._s.variables,
                "date": datetime.now(ZoneInfo(self._s.timezone)).date().isoformat(),
                "user_id": user_id,
            }
        )
