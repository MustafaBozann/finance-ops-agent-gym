"""Regenerates the README figures: python docs/charts/make_charts.py (no dependencies)."""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from chartlib import bar_chart, grid_chart, load_logos  # noqa: E402
load_logos(HERE)

bar_chart(HERE, "volume", "Frontier pass rate falls as volume grows",
          "Share of instances passed (k = 1). Same rules at every size; only the number of records changes.",
          ["Standard size", "3x records", "6x records"],
          [("GPT-6.2 Sol", "s1", "openai"), ("Nemotron-super 120B", "s2", "nvidia")],
          [[(11/12, "11/12"), (10/12, "10/12"), (2/5, "2/5")],
           [(3/4, "3/4"), (0, "0/3"), None]])
