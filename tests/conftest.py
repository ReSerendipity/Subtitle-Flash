import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _wav_path(name: str) -> str:
    return os.path.join(ROOT, "assets", "samples", name)
