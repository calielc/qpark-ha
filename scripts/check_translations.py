"""Check that the translations, services and exceptions of the integration agree."""

import json
from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parent.parent / "custom_components" / "qpark"


def main() -> int:
    """Print every mismatch and return the number of them."""
    strings = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
    services = yaml.safe_load((ROOT / "services.yaml").read_text(encoding="utf-8"))
    code = "\n".join(path.read_text(encoding="utf-8") for path in ROOT.glob("*.py"))
    problems = []

    if strings != english:
        problems.append("translations/en.json differs from strings.json")

    for name, service in services.items():
        translated = strings.get("services", {}).get(name)
        if translated is None:
            problems.append(f"service {name} has no translation")
            continue
        problems.extend(
            f"service {name} field {field} has no translation"
            for field in service.get("fields", {})
            if field not in translated.get("fields", {})
        )

    used_keys = set(re.findall(r'translation_key="([a-z_]+)"', code))
    used_keys.update(re.findall(r'translation_key = "([a-z_]+)"', code))
    known = set(strings.get("exceptions", {})) | set(strings.get("selector", {}))
    for domain_keys in strings.get("entity", {}).values():
        known.update(domain_keys)
    problems.extend(
        f"translation key {key} is used in code but not in strings.json" for key in sorted(used_keys - known)
    )

    for problem in problems:
        print(problem)
    return len(problems)


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
