"""Extract a JSON answer from chat text and check it against the small schema subset TripForge uses.

Chat assistants wrap JSON in prose or code fences. The operator pastes whatever the assistant
returned, so the bridge finds the object itself and explains a mismatch in plain Russian.
"""

import json
import re

MAX_ANSWER_CHARS = 60000
FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.S)
TYPE_NAMES = {
    "object": "объект", "array": "список", "string": "строка", "integer": "целое число",
    "number": "число", "boolean": "да/нет", "null": "null",
}


class AnswerError(ValueError):
    """The pasted answer cannot be used. ``problems`` lists readable reasons."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


def _balanced(text, start):
    depth, quoted, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None


def extract_json(text):
    """Return the first JSON object found in ``text``: whole text, a fenced block, or a balanced fragment."""
    if not isinstance(text, str) or not text.strip():
        raise AnswerError(["Ответ пустой. Вставьте JSON, который вернул ИИ."])
    if len(text) > MAX_ANSWER_CHARS:
        raise AnswerError([f"Ответ длиннее {MAX_ANSWER_CHARS} символов. Скопируйте только JSON."])
    cleaned = text.strip().lstrip("﻿")
    candidates = [cleaned, *(block.strip() for block in FENCE.findall(cleaned))]
    for position, char in enumerate(cleaned):
        if char == "{":
            fragment = _balanced(cleaned, position)
            if fragment:
                candidates.append(fragment)
                break
    for candidate in candidates:
        # Typographic quotes appear when a chat page "prettifies" the answer.
        for variant in (candidate, candidate.replace("“", '"').replace("”", '"')):
            try:
                value = json.loads(variant)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                return value
    raise AnswerError(["В ответе не найден JSON-объект. Скопируйте ответ целиком или только блок с JSON."])


def _types(schema):
    kind = schema.get("type")
    return [kind] if isinstance(kind, str) else list(kind or [])


def _matches(value, kind):
    if kind == "null":
        return value is None
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    return True


def problems(value, schema, path="ответ", limit=8):
    """Return up to ``limit`` readable mismatches between ``value`` and ``schema``."""
    found = []

    def walk(item, rule, where):
        if len(found) >= limit:
            return
        kinds = _types(rule)
        if kinds and not any(_matches(item, kind) for kind in kinds):
            expected = " или ".join(TYPE_NAMES.get(kind, kind) for kind in kinds)
            found.append(f"{where}: ожидается {expected}")
            return
        if "enum" in rule and item is not None and item not in rule["enum"]:
            found.append(f"{where}: допустимо только {', '.join(map(str, rule['enum']))}")
        if isinstance(item, dict) and "properties" in rule:
            for key in rule.get("required", ()):
                if key not in item:
                    found.append(f"{where}: нет поля «{key}»")
            if rule.get("additionalProperties") is False:
                for key in item:
                    if key not in rule["properties"]:
                        found.append(f"{where}: лишнее поле «{key}»")
            for key, child in rule["properties"].items():
                if key in item:
                    walk(item[key], child, f"{where}.{key}")
        if isinstance(item, list) and isinstance(rule.get("items"), dict):
            for index, child in enumerate(item[:200]):
                walk(child, rule["items"], f"{where}[{index}]")

    walk(value, schema, path)
    return found


def lenient(value, schema):
    """Fill missing nullable fields with null so a slightly short answer is still usable."""
    if isinstance(value, dict) and "properties" in schema:
        result = dict(value)
        for key, rule in schema["properties"].items():
            if key not in result and "null" in _types(rule):
                result[key] = None
            elif key in result:
                result[key] = lenient(result[key], rule)
        if schema.get("additionalProperties") is False:
            result = {key: item for key, item in result.items() if key in schema["properties"]}
        return result
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [lenient(item, schema["items"]) for item in value]
    return value


def parse_answer(text, schema):
    value = extract_json(text)
    if schema:
        expected = set(schema.get("properties", {}))
        if expected and isinstance(value, dict) and not expected & set(value):
            # A JSON with none of the expected fields is an answer to some other question.
            raise AnswerError([f"В ответе нет ни одного нужного поля. Ожидаются: {', '.join(sorted(expected))}."])
        value = lenient(value, schema)
        issues = problems(value, schema)
        if issues:
            raise AnswerError(issues)
    return value
