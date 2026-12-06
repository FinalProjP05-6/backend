"""Load the Backend-specific Jev questions shipped with the worker."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.rule_engine.policy_loader import parse_policy_yaml


Text = Annotated[str, StringConstraints(pattern=r"\S")]
Probability = Annotated[float, Field(ge=0, le=1)]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    ask: Text
    prompt_version: Text


class TuitionChoice(Question):
    options: dict[Text, Text] = Field(min_length=2)
    confidence_threshold: Probability


class ItemQuestion(Question):
    support_option_description: Text
    exclude_option_description: Text
    review_option_description: Text
    confidence_threshold: Probability


class ReadabilityQuestion(Question):
    score_levels: list[Text] = Field(min_length=5, max_length=5)


class RuntimeQuestions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    document_kind: TuitionChoice
    term_regular: TuitionChoice
    school_registry_preamble: Text
    item_class: ItemQuestion
    readability: ReadabilityQuestion


@lru_cache(maxsize=1)
def runtime_questions() -> RuntimeQuestions:
    path = Path(__file__).with_name("jev_questions.yaml")
    return RuntimeQuestions.model_validate(parse_policy_yaml(path.read_bytes()))
