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
        self.assertNotIn("set -x", text)

    def test_web_key_is_generated_but_never_printed(self):
        text = (DEPLOY / "bin" / "deploy.sh").read_text(encoding="utf-8")
        self.assertIn("WEB_ENV=/etc/yuuyake/web.env", text)
        gen = [line for line in text.splitlines() if "secrets." in line]
        self.assertEqual(len(gen), 1)
        self.assertRegex(gen[0], r'\| sudo tee "\$WEB_ENV" > /dev/null$')
        self.assertIn('sudo install -m 0600 -o root -g root /dev/null "$WEB_ENV"', text)
        unit = (DEPLOY / "systemd" / "yuuyake-web.service").read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=-/etc/yuuyake/web.env", unit)
        self.assertIn("--host 127.0.0.1 --port 8797", unit)
        self.assertIn("WEB_HEALTH=http://127.0.0.1:8797/api/health", text)

    def test_nginx_template(self):
        text = (DEPLOY / "nginx" / "yuuyake-web.conf").read_text(encoding="utf-8")
        self.assertNotIn("\r", text)
        self.assertIn("listen 8082 ssl;", text)
        self.assertIn("proxy_pass http://127.0.0.1:8797;", text)
        self.assertIn("proxy_set_header X-Real-IP $remote_addr;", text)
        self.assertIn("proxy_set_header Host $http_host;", text)  # 写接口核对 Origin 与带端口的 Host
        self.assertIn("ssl_certificate @CERT_DIR@/fullchain.pem;", text)
        self.assertIsNone(re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b(?<!127\.0\.0\.1)", text), "模板里不应写 VM 的公网地址")


if __name__ == "__main__":
    unittest.main()
