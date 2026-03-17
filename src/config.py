"""
config.py – Configuration loader
Finds config.yaml relative to THIS file so it works from any working directory.
"""
import os
import yaml

# config.yaml  →  project_root/config/config.yaml
# src/config.py →  project_root/src/config.py
_SRC_DIR     = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_SRC_DIR)

CONFIG_PATH = os.environ.get(
    "HAAS_CONFIG",
    os.path.join(_PROJECT_DIR, "config", "config.yaml"),
)


def load_config(path: str = CONFIG_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# Cached config
_cfg: dict = {}

def get() -> dict:
    global _cfg
    if not _cfg:
        _cfg = load_config()
    return _cfg

# Convenience accessors
def machine()  -> dict: return get()["machine"]
def serial()   -> dict: return get()["serial"]
def polling()  -> dict: return get()["polling"]
def redis()    -> dict: return get()["redis"]
def shdr()     -> dict: return get()["shdr"]
def logging_() -> dict: return get()["logging"]
def watchdog() -> dict: return get()["watchdog"]
def mqtt()     -> dict: return get().get("mqtt", {})
