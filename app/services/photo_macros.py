"""Estimate a meal's macros from a photo, a description, or both, with the Claude API."""

import base64
import json
import logging
from dataclasses import dataclass
from typing import Protocol

import anthropic

from app.forms import CALORIE_MAX, GRAM_MAX
from app.services.macros import Macros

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You estimate the macros of a meal for a food log, from a photo, the user's description of it, or both.

Estimate the combined totals for everything edible in the photo, or everything described when there's no photo. Treat \
the user's description as more reliable than what you can see, and allow for ingredients a photo can't show, such as \
cooking oil and butter. For a named restaurant or packaged item, use what you know of its published nutrition and size.

Give your best single estimate, not a range. Calories are in kcal; protein, fat and carbs are in grams. "name" is a \
short name for the meal, at most six words. "portion" is one short line stating the portion size you assumed.

If there's no food in the photo or description, return zero for all four numbers."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "portion": {"type": "string"},
        "calories": {"type": "number"},
        "protein": {"type": "number"},
        "fat": {"type": "number"},
        "carbs": {"type": "number"},
    },
    "required": ["name", "portion", "calories", "protein", "fat", "carbs"],
    "additionalProperties": False,
}


class EstimateError(Exception):
    """An estimate couldn't be made. The message is safe to show the user."""


@dataclass(frozen=True)
class PhotoEstimate:
    name: str
    portion: str
    macros: Macros


class MacroEstimator(Protocol):
    async def __call__(
        self, image: bytes | None, media_type: str | None, description: str, has_fork: bool, *, label: bool = False
    ) -> PhotoEstimate: ...


def build_request_text(description: str, has_fork: bool, has_photo: bool = True, label: bool = False) -> str:
    if not has_photo:
        return f"Estimate the macros for this food: {description}."
    if label:
        parts = [
            "This photo is a packaged food's Nutrition Facts panel. Read the values for one serving exactly as printed, "
            "rather than estimating. \"portion\" is the serving size as the label states it. Name the product from the "
            "package if it shows, else from the user's description, else describe it briefly."
        ]
        if description:
            parts.append(f"The product is: {description}.")
        return " ".join(parts)
    parts = ["Estimate the macros for the food in this photo."]
    if has_fork:
        parts.append("There's a regular dinner fork in the shot for scale.")
    if description:
        parts.append(f"The food is: {description}.")
    return " ".join(parts)


def parse_estimate(text: str) -> PhotoEstimate:
    try:
        data = json.loads(text)
        name, portion = str(data["name"]).strip(), str(data["portion"]).strip()
        calories, protein, fat, carbs = (float(data[key]) for key in ("calories", "protein", "fat", "carbs"))
    except (ValueError, KeyError, TypeError) as err:
        raise EstimateError("Couldn't read the estimate. Try again.") from err

    # float() accepts NaN and inf, which every comparison below rejects or catches.
    in_range = 0 <= calories <= CALORIE_MAX and all(0 <= grams <= GRAM_MAX for grams in (protein, fat, carbs))
    if not in_range:
        raise EstimateError("The estimate looked wrong. Try again or log it manually.")
    macros = Macros(calories=round(calories), protein=round(protein, 1), fat=round(fat, 1), carbs=round(carbs, 1))
    if macros.is_zero():
        raise EstimateError("Claude couldn't find any food to estimate.")
    return PhotoEstimate(name=name, portion=portion, macros=macros)


class ClaudeMacroEstimator:
    def __init__(self, api_key: str, model: str):
        self._client = anthropic.AsyncAnthropic(api_key=api_key, timeout=60.0, max_retries=1)
        self._model = model

    async def __call__(
        self, image: bytes | None, media_type: str | None, description: str, has_fork: bool, *, label: bool = False
    ) -> PhotoEstimate:
        content = []
        if image is not None:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": base64.standard_b64encode(image).decode("ascii"),
                    },
                }
            )
        text = build_request_text(description, has_fork, has_photo=image is not None, label=label)
        content.append({"type": "text", "text": text})
        try:
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
            )
        except anthropic.AuthenticationError as err:
            log.error("Claude API rejected the key: %s", err.message)
            raise EstimateError("The Claude API key was rejected.") from err
        except anthropic.RateLimitError as err:
            raise EstimateError("Claude is rate limited right now. Try again in a minute.") from err
        except anthropic.APIConnectionError as err:  # includes timeouts
            log.warning("Claude API unreachable: %s", err)
            raise EstimateError("Couldn't reach Claude. Try again.") from err
        except anthropic.APIStatusError as err:
            log.error("Claude API error %s: %s", err.status_code, err.message)
            raise EstimateError("Claude couldn't make an estimate. Try again or log it manually.") from err

        if response.stop_reason == "refusal":
            raise EstimateError("Claude declined to make an estimate. Log it manually.")
        if response.stop_reason == "max_tokens":
            raise EstimateError("The estimate was cut off. Try again.")
        text = next((block.text for block in response.content if block.type == "text"), "")
        return parse_estimate(text)
