#!/usr/bin/env python3
"""Select a GitHub SSH signing key for the first signed commit on this machine."""

import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile


REGISTER = "Register a public key as a Signing Key at https://github.com/settings/ssh/new."


def public_key(line):
    # Comments in a .pub file, the agent and GitHub can all be different.
    fields = line.split()
    return " ".join(fields[:2]) if len(fields) >= 2 else ""


def github_keys():
    api = ["gh", "api", "--hostname", "github.com"]
    login = subprocess.check_output([*api, "user", "--jq", ".login"], text=True).strip()
    keys = subprocess.check_output(
        [*api, "--paginate", f"users/{login}/ssh_signing_keys?per_page=100", "--jq", ".[].key"],
        text=True,
    )
    registered = {public_key(line) for line in keys.splitlines() if line.strip()}
    if not registered:
        sys.exit(f"No SSH signing keys are registered for {login}. {REGISTER}")
    return registered


def agent_keys():
    result = subprocess.run(["ssh-add", "-L"], stdout=subprocess.PIPE, text=True, errors="replace")
    if result.returncode == 1:  # An available agent with no identities.
        return set()
    if result.returncode:
        sys.exit("Cannot connect to ssh-agent. Start or unlock the agent and retry.")
    return {public_key(line) for line in result.stdout.splitlines()}


def candidates(registered, loaded):
    # An agent identity also works when no public key file is present.
    choices = {key: None for key in sorted(registered & loaded)}
    for path in sorted((Path.home() / ".ssh").glob("*.pub")):
        if not path.is_file():
            continue
        try:
            key = public_key(path.read_text(errors="replace"))
        except OSError:
            continue
        if key in registered and (key in loaded or path.with_suffix("").is_file()):
            if choices.get(key) is None:
                choices[key] = path
    if not choices:
        sys.exit(f"No locally usable key matches your GitHub signing keys. "
                 f"Make a registered key available locally or register a local key. {REGISTER}")
    return list(choices.items())


def fingerprint(key):
    info = subprocess.check_output(["ssh-keygen", "-E", "sha256", "-lf", "-"],
                                   input=key + "\n", text=True)
    return info.split()[1]


def choose(choices, reader, screen):
    print("Select an SSH key for Git commit signing:", file=screen)
    numbered = {str(i): choice for i, choice in enumerate(choices, 1)}
    for number, (key, path) in numbered.items():
        label = repr(str(path)) if path else "ssh-agent"
        print(f"  {number}) {fingerprint(key)}  {label}", file=screen)
    while True:
        print("Key number (Enter to cancel): ", file=screen, end="", flush=True)
        answer = reader.readline().strip()
        if not answer:
            sys.exit("Signing key selection canceled.")
        if answer in numbered:
            return numbered[answer]
        print("Enter a number from the list.", file=screen)


def load_key(key, path, reader, screen):
    private = path.with_suffix("")
    # ssh-keygen -lf prefers an adjacent .pub file. Inspect the private file
    # independently so a stale .pub cannot add another identity to the agent.
    with tempfile.TemporaryDirectory() as directory:
        key_file = Path(directory) / "identity"
        key_file.symlink_to(private)
        info = subprocess.run(["ssh-keygen", "-E", "sha256", "-lf", key_file],
                              capture_output=True, text=True)
    if info.returncode == 0:
        matches = info.stdout.split()[1] == fingerprint(key)
    else:
        # Older PEM keys may require decryption to extract their public key.
        derived = subprocess.check_output(["ssh-keygen", "-yf", private], stdin=reader,
                                          stderr=screen, text=True)
        matches = public_key(derived) == key
    if not matches:
        sys.exit(f"The private key does not match {path}. Check the key pair and retry.")
    subprocess.run(["ssh-add", "-k", private], stdin=reader, stdout=screen, stderr=screen, check=True)
    if key not in agent_keys():
        sys.exit(f"The SSH agent did not load the selected key from {path}.")


def configure(config, reader, screen):
    # Another commit may already have finished setup while Git was starting.
    existing = subprocess.run(["git", "config", "--file", config, "--get", "user.signingKey"],
                              stdout=subprocess.DEVNULL)
    if existing.returncode == 0:
        sys.exit(f"A signing key is already set in {config}. Retry with Git reading that config.")
    if existing.returncode != 1:
        sys.exit(f"Cannot read Git configuration at {config}.")

    registered = github_keys()
    loaded = agent_keys()
    key, path = choose(candidates(registered, loaded), reader, screen)
    if key not in loaded:
        load_key(key, path, reader, screen)

    literal = "key::" + key
    value = str(path or literal)
    write = ["git", "config", "--file", config]
    subprocess.run([*write, "user.signingKey", value], check=True)
    if "GIT_CONFIG_GLOBAL" in os.environ:
        effective = subprocess.run(["git", "config", "--get", "user.signingKey"],
                                   capture_output=True, text=True)
        if effective.returncode or effective.stdout.rstrip("\n") != value:
            subprocess.run([*write, "--fixed-value", "--unset", "user.signingKey", value], check=True)
            sys.exit(f"GIT_CONFIG_GLOBAL must include {config} to reuse the selected signing key.")
    print(literal)


def main():
    try:
        reader = open("/dev/tty", encoding="utf-8")
    except OSError:
        sys.exit("Choosing a Git signing key requires a terminal. Retry the commit in a terminal.")
    with reader, open("/dev/tty", "w", encoding="utf-8") as screen:
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        directory = config_home / "git"
        directory.mkdir(parents=True, exist_ok=True)
        # Serialize first-time setup without creating a persistent lock file.
        lock = os.open(directory, os.O_RDONLY)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit("Signing key selection is open in another terminal. Finish it and retry.")
            configure(directory / "config", reader, screen)
        finally:
            os.close(lock)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Signing key selection canceled.")
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
