import json


def parse_vlm_json_output(json_output: str) -> str:
    """
    Parses JSON output from the VLM, removing markdown fencing and control characters.
    """
    lines = json_output.splitlines()
    for i, line in enumerate(lines):
        if line.strip().lower() == "```json":
            json_output = "\n".join(lines[i + 1 :])
            json_output = json_output.split("```")[0]
            break
    return json_output.replace("\x02", "").strip()


def robust_json_load(text: str):
    """Attempts to load JSON, returning None if parsing fails."""
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        print(f"JSONDecodeError: {e} in text: {text[:50]}...")
        return None


def save_json(data, filepath, indent=4, ensure_ascii=False):
    """Saves data to a JSON file."""
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent, ensure_ascii=ensure_ascii)


def load_json(filepath):
    """Loads data from a JSON file."""
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)
