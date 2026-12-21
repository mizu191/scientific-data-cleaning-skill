# -*- coding: utf-8 -*-
"""Shared synthetic-case helpers; no official case data."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class CaseMixin:
    def setUp(self):
        test_root = os.environ.get("CLEANING_TEST_ROOT")
        self.temp = None if test_root else tempfile.TemporaryDirectory()
        self.base = (Path(test_root) / f"v4-{uuid.uuid4().hex}") if test_root else Path(self.temp.name)
        self.base.mkdir(parents=True, exist_ok=True)
        self.inputs = self.base / "input"
        self.inputs.mkdir()

    def tearDown(self):
        if self.temp is not None:
            self.temp.cleanup()
        else:
            shutil.rmtree(self.base, ignore_errors=True)

    def write_input(self, name, content):
        path = self.inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        elif isinstance(content, (dict, list)):
            path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        else:
            path.write_text(str(content), encoding="utf-8")
        return path

    def write_case(self, case):
        return self.write_input("case.json", case)

    def run_pipeline(self, name="out", rules=None):
        output = self.base / name
        command = [sys.executable, str(SCRIPTS / "autopilot.py"),
                   "--case", str(self.inputs / "case.json"), "--task", str(self.inputs / "task.md"),
                   "--input-dir", str(self.inputs), "--work", str(self.base / f"{name}_work"),
                   "--output", str(output)]
        if not (self.inputs / "task.md").exists():
            command.remove("--task")
            command.remove(str(self.inputs / "task.md"))
        if rules:
            command.extend(["--rules", str(rules)])
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        return completed, output, result

    def verify(self, output):
        return subprocess.run([sys.executable, str(SCRIPTS / "verify_report.py"), "--output", str(output)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
