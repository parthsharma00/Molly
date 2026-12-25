"""Lets Windows start Molly at sign-in, where the working folder is not the Molly folder."""
import sys
from pathlib import Path

sys.path[0] = str(Path(__file__).resolve().parent.parent)

from molly.__main__ import start  # noqa: E402

start()
