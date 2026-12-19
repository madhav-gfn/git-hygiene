from importlib import resources

PROMPT_VERSION = "v2"


def load(name: str) -> str:
    return resources.files(__package__).joinpath(f"{name}.txt").read_text(encoding="utf-8")
