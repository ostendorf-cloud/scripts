# SPDX-License-Identifier: Apache-2.0
import re

JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"(?:\s*:)?|[{}]')


def json_values(line: str) -> str:
    """Mask keys and object delimiters without moving columns or hiding placeholders."""
    return JSON_TOKEN.sub(lambda m: m[0] if m[0].endswith('"') else " " * len(m[0]), line)
