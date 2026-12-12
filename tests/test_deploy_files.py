import json
import re
import unittest

from helpers import ROOT

DEPLOY = ROOT / "deploy"


class DeployFilesTest(unittest.TestCase):
    def test_units_are_templates_without_hardcoded_home(self):
        for unit in (DEPLOY / "systemd").iterdir():
            text = unit.read_text(encoding="utf-8")
            with self.subTest(unit=unit.name):
                self.assertNotIn("\r", text)
                self.assertIsNone(re.search(r"/home/[a-z]", text), "单元里不应写死家目录")
                if unit.suffix == ".service":
                    self.assertIn("User=@USER@", text)
                    self.assertIn("ReadWritePaths=@HOME@/.local/share/yuuyake", text)
                    self.assertRegex(text, r"(?m)^ProtectSystem=(strict|full)$")
                    self.assertNotIn("label.env", text)

    def test_health_port_consistent(self):
        project = json.loads((DEPLOY / "remote-dashboard" / "project.json").read_text(encoding="utf-8"))
        deploy_sh = (DEPLOY / "bin" / "deploy.sh").read_text(encoding="utf-8")
        toml = (ROOT / "config" / "collector.toml").read_text(encoding="utf-8")
        port = re.search(r"^port = (\d+)", toml, re.M).group(1)
        self.assertEqual(project["healthUrl"], f"http://127.0.0.1:{port}/health")
        self.assertIn(f"HEALTH=http://127.0.0.1:{port}/health", deploy_sh)
        self.assertEqual(project["unit"], "yuuyake-collector.service")
        for unit in project["relatedUnits"]:
            self.assertTrue((DEPLOY / "systemd" / unit).exists(), unit)

    def test_every_unit_is_installed_by_deploy(self):
        deploy_sh = (DEPLOY / "bin" / "deploy.sh").read_text(encoding="utf-8")
        units = re.search(r"^UNITS=\((.*)\)$", deploy_sh, re.M).group(1).split()
        self.assertEqual(sorted(units), sorted(p.name for p in (DEPLOY / "systemd").iterdir()))
        timers = re.search(r"^TIMERS=\((.*)\)$", deploy_sh, re.M).group(1).split()
        self.assertEqual(sorted(timers), sorted(u for u in units if u.endswith(".timer")))

    def test_deploy_script_shape(self):
        text = (DEPLOY / "bin" / "deploy.sh").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/bash\n"))
        self.assertNotIn("\r", text)
        self.assertIn("set -Eeuo pipefail", text)


if __name__ == "__main__":
    unittest.main()
