"""Local administrative commands for Buddies authentication."""

from __future__ import annotations

import argparse
import getpass

try:
    import auth
except ImportError:  # python -m backend.cli
    from . import auth


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    enroll = sub.add_parser("enroll")
    enroll.add_argument("--wallet", required=True)
    devices = sub.add_parser("devices")
    devices_sub = devices.add_subparsers(dest="devices_command", required=True)
    devices_sub.add_parser("list")
    revoke = devices_sub.add_parser("revoke")
    revoke.add_argument("jti")
    args = parser.parse_args()
    conn = auth.init_db()
    if args.command == "enroll":
        token = getpass.getpass("Enrollment token: ")
        auth.complete_cli_enrollment(conn, args.wallet, token)
        print(f"Pending owner recorded: {auth._validate_wallet(args.wallet)}")
        return 0
    if args.devices_command == "list":
        for row in auth.list_devices(conn):
            print(row)
        return 0
    if not auth.revoke_device(conn, args.jti):
        raise SystemExit("device token not found or already revoked")
    print(f"Revoked device token: {args.jti}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
