#!/usr/bin/env python3
"""test_healthcheck_map.py -- fixtures for healthcheck.py's README `## File map`
parser (_readme_system_config_tokens) and the live README-vs-disk match.

    python3 System_Config/test_healthcheck_map.py
"""
import os
import sys
import unittest
from pathlib import Path

HERE = Path(os.path.abspath(__file__)).parent
sys.path.insert(0, str(HERE))
import healthcheck  # noqa: E402

parse = healthcheck._readme_system_config_tokens


class ParserTests(unittest.TestCase):
    def test_collects_only_file_map_section(self):
        text = "## Other\nnoise.py\n## File map\nprose.py\n```\na.py · b.sh · c.json · d.md\n```\n## Next\ne.py\n"
        self.assertEqual(parse(text), ["a.py", "b.sh", "c.json"])

    def test_missing_section_is_empty(self):
        self.assertEqual(parse("## Scripts\nx.py\n"), [])

    def test_dedupes_and_sorts(self):
        self.assertEqual(parse("## File map\n```\nz.py a.py z.py\n```\n"), ["a.py", "z.py"])


class LiveReadmeTests(unittest.TestCase):
    def test_readme_matches_disk(self):
        text = healthcheck.SYSCFG_README.read_text(encoding="utf-8")
        drift = sorted(set(parse(text)) ^ set(healthcheck._disk_system_config_tokens()))
        self.assertEqual(drift, [])


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
