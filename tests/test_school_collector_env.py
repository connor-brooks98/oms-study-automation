"""School Scout's shell launchers must not mix Hermes and Study Hub Python paths."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "integrations" / "school-scout"


class SchoolCollectorEnvTest(unittest.TestCase):
    def test_collectors_do_not_inherit_foreign_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            entry = home / "Developer/oms-study-automation/.venv/bin/oms-hub"
            entry.parent.mkdir(parents=True)
            # Assert the child environment and arguments, not a particular wrapper syntax.
            entry.write_text(
                "#!/bin/bash\n"
                "[[ -z ${PYTHONPATH-} && -z ${PYTHONHOME-} ]] || exit 71\n"
                'printf "%s\\n" "$@"\n'
                "exit 27\n"
            )
            entry.chmod(0o700)
            calendar = home / ".local/libexec/oms-calendar-view/local.ics"
            for script, args in [
                ("syllabi_due.sh", ["syllabi-due"]),
                ("panopto_due.sh", ["panopto-due", "--calendar", str(calendar)]),
            ]:
                with self.subTest(script=script):
                    result = subprocess.run(
                        ["/bin/bash", str(SCRIPTS / script)],
                        env={
                            "HOME": str(home),
                            "PATH": os.defpath,
                            "PYTHONPATH": str(home / "foreign-site-packages"),
                            "PYTHONHOME": str(home / "foreign-interpreter"),
                        },
                        cwd=home,
                        text=True,
                        capture_output=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 27, "The app's exit code must survive")
                    self.assertEqual(result.stdout.splitlines(), args)
                    self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
