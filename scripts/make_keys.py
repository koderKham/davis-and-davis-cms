"""Create the app's secret keys.

  python scripts/make_keys.py --local
      writes a .env file for running on your own computer
  python scripts/make_keys.py --heroku APP_NAME [--url https://cases.yourfirm.com]
      prints the one command that configures your Heroku app
"""
import argparse
import os
import secrets

from cryptography.fernet import Fernet

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
g = p.add_mutually_exclusive_group(required=True)
g.add_argument("--local", action="store_true")
g.add_argument("--heroku", metavar="APP_NAME")
p.add_argument("--url", help="the address people will use, starting with https://")
p.add_argument("--timezone", default="America/New_York")
a = p.parse_args()
values = {"SECRET_KEY": secrets.token_urlsafe(48), "DATA_KEY": Fernet.generate_key().decode(), "FIRM_TIMEZONE": a.timezone}

if a.local:
    if os.path.exists(".env"):
        raise SystemExit(".env already exists, so nothing was changed. New keys would make stored documents unreadable.")
    values.update(PUBLIC_URL="http://localhost:5000", SECURE_COOKIES="0", BEHIND_PROXY="0", REQUIRE_2FA="0")
    with os.fdopen(os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.writelines(f"{k}={v}\n" for k, v in values.items())
    print("Wrote .env")
else:
    if not a.url or not a.url.startswith("https://"):
        raise SystemExit("Add --url with the address Heroku gave your app, for example --url https://your-app-1234.herokuapp.com")
    values.update(PUBLIC_URL=a.url.rstrip("/"), SECURE_COOKIES="1", BEHIND_PROXY="1", REQUIRE_2FA="1")
    print("Run this once. Running it again with new keys would make stored documents unreadable.\n")
    print("heroku config:set " + " ".join(f"{k}={v}" for k, v in values.items()) + f" --app {a.heroku}")
    print("\nThen save DATA_KEY in your password manager. Without it, stored documents cannot be opened.")
