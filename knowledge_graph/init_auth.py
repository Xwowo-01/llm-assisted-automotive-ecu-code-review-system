"""Create the project-local Docker secret once. Never print it."""
import os
from pathlib import Path
import secrets

AUTH = Path(__file__).resolve().parent / ".local" / "neo4j_auth"


def main():
    AUTH.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(AUTH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not AUTH.read_text(encoding="ascii").strip().startswith("neo4j/"):
            raise ValueError(f"Existing credential file has an unexpected format: {AUTH}")
    else:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write("neo4j/" + secrets.token_urlsafe(32))
    print(f"Neo4j local credential file: {AUTH}")


if __name__ == "__main__":
    main()
