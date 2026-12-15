"""Create private lab secrets without printing them or overwriting local files."""

import base64
import os
from pathlib import Path
import secrets

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    path = ROOT / ".env"
    values = {
        "SQLSERVER_PASSWORD": "SfL!9" + secrets.token_urlsafe(32),
        "MONGO_ROOT_PASSWORD": secrets.token_urlsafe(36),
        "MONGO_CLUSTER_KEY": base64.b64encode(secrets.token_bytes(512)).decode("ascii"),
        "PASSENGER_API_TOKEN": secrets.token_urlsafe(32),
        "PASSENGER_DEMO_ID": "1",
        "ADMIN_API_TOKEN": secrets.token_urlsafe(32),
    }
    lines = []
    template = (ROOT / ".env.example").read_text().splitlines()
    template_keys = {line.partition("=")[0] for line in template if "=" in line}
    for line in template:
        name, separator, _ = line.partition("=")
        lines.append(f"{name}={values[name]}" if separator and name in values else line)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_text()
        present = {line.partition("=")[0] for line in existing.splitlines() if "=" in line}
        missing = [f"{key}={value}" for key, value in values.items()
                   if key in template_keys
                   if key in {"PASSENGER_API_TOKEN", "PASSENGER_DEMO_ID", "ADMIN_API_TOKEN"} and key not in present]
        if missing:
            with path.open("a") as output:
                if existing and not existing.endswith("\n"):
                    output.write("\n")
                output.write("\n".join(missing) + "\n")
            path.chmod(0o600)
            print("Added missing Phase 9 API settings to the private .env; existing values were preserved.")
        else:
            print("Existing .env preserved. Check its settings privately against .env.example.")
        return
    with os.fdopen(descriptor, "w") as output:
        output.write("\n".join(lines) + "\n")
    print("Created private .env with generated credentials; values were not displayed.")


if __name__ == "__main__":
    main()
