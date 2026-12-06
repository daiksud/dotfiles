import errno
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import termios
import time
import unittest


GIT_PACKAGE = Path(__file__).resolve().parents[2] / "git"


class GitSigningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")  # Short ssh-agent socket path on macOS.
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.config = self.home / "xdg/git/config"
        self.config.parent.mkdir(parents=True)
        self.repo = self.home / "checkout"
        self.ssh = self.home / ".ssh"
        self.ssh.mkdir(mode=0o700)
        self.registered = self.home / "github-signing-keys"
        self.registered.touch()
        self.calls = self.home / "gh-calls"
        self.calls.touch()
        self.env = {
            "HOME": str(self.home), "PATH": f"{self.home}:{os.environ['PATH']}",
            "XDG_CONFIG_HOME": str(self.config.parents[1]), "GIT_CONFIG_NOSYSTEM": "1",
            "SSH_AUTH_SOCK": str(self.home / "agent.sock"), "LC_ALL": "C",
        }

        # Model Stow without letting a regression overwrite the real checkout.
        config_source = self.home / "shared.gitconfig"
        shutil.copyfile(GIT_PACKAGE / ".gitconfig", config_source)
        (self.home / ".gitconfig").symlink_to(config_source)
        self.addCleanup(lambda: self.assertEqual((GIT_PACKAGE / ".gitconfig").read_bytes(), config_source.read_bytes()))
        helper = Path(".local/libexec/git-select-signing-key.py")
        (self.home / helper.parent).mkdir(parents=True)
        (self.home / helper).symlink_to(GIT_PACKAGE / helper)

        gh = self.home / "gh"
        gh.write_text("""#!/bin/sh
echo "$*" >> "$HOME/gh-calls"
if [ -f "$HOME/gh-unavailable" ]; then echo "GitHub unavailable" >&2; exit 1; fi
case " $* " in
  *" user "*) echo alice ;;
  *" users/alice/ssh_signing_keys"*) cat "$HOME/github-signing-keys" ;;
  *) exit 2 ;;
esac
""")
        gh.chmod(0o755)
        agent = self.command("ssh-agent", "-a", self.env["SSH_AUTH_SOCK"], "-s")
        self.addCleanup(os.kill, int(re.search(r"SSH_AGENT_PID=(\d+)", agent.stdout)[1]), signal.SIGTERM)
        self.command("git", "init", "-q", self.repo)
        self.command("git", "config", "--file", self.config, "user.name", "Test Signer")
        self.command("git", "config", "--file", self.config, "user.email", "signer@example.org")

    def command(self, *args, check=True):
        return subprocess.run(args, env=self.env, cwd=self.repo if self.repo.exists() else self.home,
                              capture_output=True, text=True, check=check, timeout=10, start_new_session=True)

    def interactive_commit(self, answer="1", passphrase=None):
        master, slave = pty.openpty()
        try:
            with subprocess.Popen(["git", "commit", "--allow-empty", "-m", "signed"], cwd=self.repo,
                                  env=self.env, stdin=slave, stdout=slave, stderr=slave,
                                  start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0)) as proc:
                os.close(slave)
                os.write(master, (answer + "\n").encode())
                output = bytearray()
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if not select.select([master], [], [], 0.1)[0]:
                        if proc.poll() is not None:
                            break
                        continue
                    try:
                        data = os.read(master, 8192)
                    except OSError as exc:
                        if exc.errno != errno.EIO:  # Linux PTYs indicate EOF with EIO.
                            raise
                        break
                    if not data:
                        break
                    output.extend(data)
                    if passphrase and b"Enter passphrase" in output:
                        os.write(master, (passphrase + "\n").encode())
                        passphrase = None
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
                    self.fail(f"Timed out waiting for Git: {output.decode()}")
                return proc.wait(timeout=5), output.decode()
        finally:
            os.close(master)

    def make_key(self, private_key, register=True, passphrase=""):
        self.command("ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-f", private_key)
        public_key = Path(str(private_key) + ".pub")
        key = " ".join(public_key.read_text().split()[:2])
        if register:
            with self.registered.open("a") as registered:
                registered.write(key + " remote-comment\n")
        with (self.ssh / "allowed_signers").open("a") as signers:
            signers.write("signer@example.org " + key + "\n")
        return public_key

    def assert_no_selection(self):
        self.assertEqual(1, self.command("git", "config", "--get", "user.signingkey", check=False).returncode)

    def test_selection_loads_only_the_chosen_key_and_signs_across_repositories(self):
        unrelated = self.make_key(self.ssh / "unregistered", register=False)
        candidates = {}
        passphrase = "test passphrase"
        for name in ("first candidate", "second candidate"):
            pub = self.make_key(self.ssh / name, passphrase=passphrase)
            candidates[self.command("ssh-keygen", "-lf", pub).stdout.split()[1]] = pub
        code, dialog = self.interactive_commit(answer="2", passphrase=passphrase)
        self.assertEqual(0, code, dialog)
        self.assertIn("Enter passphrase", dialog)
        fingerprints = re.findall(r"SHA256:[A-Za-z0-9+/]+", dialog)
        self.assertCountEqual(list(candidates), fingerprints)
        fingerprint = fingerprints[1]
        public_key = candidates[fingerprint]
        self.assertNotIn(self.command("ssh-keygen", "-lf", unrelated).stdout.split()[1], dialog)
        self.command("git", "verify-commit", "HEAD")
        loaded = self.command("ssh-add", "-l").stdout.splitlines()
        self.assertEqual([fingerprint], [line.split()[1] for line in loaded])
        self.assertEqual(str(public_key), self.command("git", "config", "--file", self.config,
                                                     "--path", "--get", "user.signingkey").stdout.strip())
        calls = self.calls.read_text()
        self.assertTrue(calls)
        self.repo = self.home / "another checkout"
        self.command("git", "init", "-q", self.repo)
        self.command("git", "commit", "--allow-empty", "-m", "reused")
        self.command("git", "verify-commit", "HEAD")
        self.assertEqual(calls, self.calls.read_text())

    def test_agent_only_key_signs_and_can_be_reused(self):
        private_key = self.home / "agent-only"
        pub = self.make_key(private_key)
        self.command("ssh-add", private_key)
        private_key.unlink()
        pub.unlink()
        code, dialog = self.interactive_commit()
        self.assertEqual(0, code, dialog)
        self.command("git", "verify-commit", "HEAD")
        self.assertTrue(self.command("git", "config", "user.signingkey").stdout.startswith("key::"))
        calls = self.calls.read_text()
        self.command("git", "commit", "--allow-empty", "-m", "reused")
        self.command("git", "verify-commit", "HEAD")
        self.assertEqual(calls, self.calls.read_text())

    def test_explicit_and_preconfigured_keys_bypass_selection(self):
        private_key = self.ssh / "existing"
        pub = self.make_key(private_key, register=False)
        self.command("ssh-add", private_key)
        self.command("git", "commit", "--allow-empty", f"-S{pub}", "-m", "explicit")
        self.command("git", "verify-commit", "HEAD")
        self.assert_no_selection()
        self.command("git", "config", "--file", self.config, "user.signingkey", pub)
        self.command("git", "commit", "--allow-empty", "-m", "configured")
        self.command("git", "verify-commit", "HEAD")
        self.assertEqual("", self.calls.read_text())

    def test_mismatched_private_key_leaves_selection_unset(self):
        private_key = self.ssh / "signing"
        self.make_key(private_key)
        other = self.home / "other"
        self.make_key(other, register=False)
        other.replace(private_key)
        code, dialog = self.interactive_commit()
        self.assertNotEqual(0, code, dialog)
        self.assertEqual(1, self.command("ssh-add", "-l", check=False).returncode)
        self.assert_no_selection()

    def test_overridden_global_config_explains_how_to_reuse_the_key(self):
        self.make_key(self.ssh / "signing")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.home / ".gitconfig")
        self.command("git", "config", "user.name", "Test Signer")
        self.command("git", "config", "user.email", "signer@example.org")
        code, dialog = self.interactive_commit()
        self.assertNotEqual(0, code, dialog)
        self.assertIn("GIT_CONFIG_GLOBAL", dialog)
        self.assertEqual(1, self.command("git", "config", "--file", self.config,
                                         "--get", "user.signingkey", check=False).returncode)

    def test_missing_and_unmatched_keys_explain_registration(self):
        for keys in ("none registered", "registered on a different machine"):
            with self.subTest(keys=keys):
                if keys != "none registered":
                    self.make_key(self.home / "remote")
                code, dialog = self.interactive_commit()
                self.assertNotEqual(0, code, dialog)
                self.assertIn("https://github.com/settings/ssh/new", dialog)
                self.assert_no_selection()

    def test_failures_leave_selection_unset(self):
        self.make_key(self.ssh / "candidate")
        result = self.command("git", "commit", "--allow-empty", "-m", "headless", check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("terminal", result.stderr.lower())
        self.assert_no_selection()
        code, dialog = self.interactive_commit(answer="")
        self.assertNotEqual(0, code, dialog)
        self.assertIn("cancel", dialog.lower())
        self.assert_no_selection()
        unavailable = self.home / "gh-unavailable"
        unavailable.touch()
        code, dialog = self.interactive_commit()
        self.assertNotEqual(0, code, dialog)
        self.assertIn("GitHub", dialog)
        self.assert_no_selection()
        unavailable.unlink()
        self.env["SSH_AUTH_SOCK"] = str(self.home / "offline.sock")
        code, dialog = self.interactive_commit()
        self.assertNotEqual(0, code, dialog)
        self.assertIn("agent", dialog.lower())
        self.assert_no_selection()


if __name__ == "__main__":
    unittest.main()
