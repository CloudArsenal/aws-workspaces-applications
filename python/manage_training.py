"""
AppStream Training Manager — config-driven day-to-day ops

Reads fleet/stack names from config.json. Use --desktop to target the DESKTOP fleet/stack.

Usage:
    python manage_training.py --start --users 5               # Start APP fleet, 5 capacity
    python manage_training.py --start --users 5 --desktop     # Start DESKTOP fleet, 5 capacity
    python manage_training.py --stop                          # Stop APP fleet
    python manage_training.py --stop --desktop                # Stop DESKTOP fleet
    python manage_training.py --status                        # Both fleet states
    python manage_training.py --scale 8                       # Scale APP fleet
    python manage_training.py --scale 8 --desktop             # Scale DESKTOP fleet
    python manage_training.py --get-url a@b.com               # APP streaming URL
    python manage_training.py --get-url a@b.com --desktop     # DESKTOP streaming URL
    python manage_training.py --get-urls a@b.com b@c.com      # Multiple APP URLs
    python manage_training.py --add-user a@b.com              # Add user to APP stack
    python manage_training.py --add-user a@b.com --desktop    # Add user to DESKTOP stack
    python manage_training.py --provision-users               # Bulk-add users from config.json
    python manage_training.py --list-users                    # All users in pool
    python manage_training.py --remove-user a@b.com           # Disable user
    python manage_training.py --sessions                      # Active sessions (both fleets)
"""

import boto3
import argparse
import json
import os
import sys
import time

# ── Config ─────────────────────────────────────────────────────────────────────

def load_config(path):
    with open(path) as f:
        return json.load(f)

def get_names(cfg, desktop=False):
    p      = cfg["project"]
    suffix = "-desktop" if desktop else ""
    return {
        "fleet": f"{p}-fleet{suffix}",
        "stack": f"{p}-stack{suffix}",
    }

# ── Session ────────────────────────────────────────────────────────────────────

def get_session(cfg, access_key=None, secret_key=None, session_token=None):
    key    = access_key    or os.environ.get("AWS_ACCESS_KEY_ID")
    secret = secret_key    or os.environ.get("AWS_SECRET_ACCESS_KEY")
    token  = session_token or os.environ.get("AWS_SESSION_TOKEN")

    if key and secret:
        session = boto3.Session(
            aws_access_key_id=key,
            aws_secret_access_key=secret,
            aws_session_token=token,
            region_name=cfg["region"],
        )
        print("  Auth: temporary credentials")
    else:
        session = boto3.Session(profile_name=cfg["profile"], region_name=cfg["region"])
        print(f"  Auth: SSO profile ({cfg['profile']})")

    identity = session.client("sts").get_caller_identity()
    print(f"  Auth OK — {identity['Arn']}\n")
    return session

# ── Fleet Controls ─────────────────────────────────────────────────────────────

def start_fleet(appstream, fleet_name, capacity):
    resp  = appstream.describe_fleets(Names=[fleet_name])
    state = resp["Fleets"][0]["State"]

    if state == "RUNNING":
        print(f"  Fleet already RUNNING — updating capacity to {capacity}")
        scale_fleet(appstream, fleet_name, capacity)
        return

    if state not in ("STOPPED", "STOPPING"):
        print(f"  Fleet is {state} — wait before starting")
        sys.exit(1)

    if state == "STOPPING":
        print("  Fleet stopping — waiting...")
        _wait_fleet(appstream, fleet_name, "STOPPED")

    appstream.update_fleet(Name=fleet_name, ComputeCapacity={"DesiredInstances": capacity})
    appstream.start_fleet(Name=fleet_name)
    _wait_fleet(appstream, fleet_name, "RUNNING")
    print(f"\n  Fleet RUNNING — {capacity} instance(s) ready")
    print(f"  Use --get-url or --get-urls to generate streaming links")


def stop_fleet(appstream, fleet_name, stack_name):
    resp  = appstream.describe_fleets(Names=[fleet_name])
    state = resp["Fleets"][0]["State"]

    if state == "STOPPED":
        print(f"  Fleet already STOPPED")
        return

    sessions = appstream.describe_sessions(FleetName=fleet_name, StackName=stack_name).get("Sessions", [])
    if sessions:
        print(f"  Disconnecting {len(sessions)} active session(s)...")
        for s in sessions:
            try:
                appstream.expire_session(SessionId=s["Id"])
            except Exception:
                pass

    appstream.stop_fleet(Name=fleet_name)
    _wait_fleet(appstream, fleet_name, "STOPPED")
    print("  Fleet STOPPED — zero streaming cost")


def scale_fleet(appstream, fleet_name, capacity):
    resp    = appstream.describe_fleets(Names=[fleet_name])
    state   = resp["Fleets"][0]["State"]
    current = resp["Fleets"][0]["ComputeCapacity"]["Desired"]

    if state != "RUNNING":
        print(f"  Fleet is {state} — can only scale a RUNNING fleet")
        sys.exit(1)

    appstream.update_fleet(Name=fleet_name, ComputeCapacity={"DesiredInstances": capacity})
    print(f"  Capacity: {current} → {capacity} instance(s)")


def _wait_fleet(appstream, fleet_name, target_state, retries=40, interval=15):
    for _ in range(retries):
        state = appstream.describe_fleets(Names=[fleet_name])["Fleets"][0]["State"]
        print(f"    Fleet state: {state}")
        if state == target_state:
            return
        time.sleep(interval)
    print(f"  Timed out waiting for {target_state}")
    sys.exit(1)

# ── User Management ────────────────────────────────────────────────────────────

def add_user(appstream, email, stack_name):
    email = email.strip().lower()
    users = appstream.describe_users(AuthenticationType="USERPOOL").get("Users", [])
    existing = {u["UserName"].lower(): u for u in users}

    if email in existing:
        u      = existing[email]
        status = u.get("Status", "UNKNOWN")
        print(f"  {email} — already exists ({status})")
    else:
        appstream.create_user(
            UserName=email,
            AuthenticationType="USERPOOL",
            FirstName=email.split("@")[0].split(".")[0].capitalize(),
            LastName="Attendee",
        )
        print(f"  {email} — added, invite sent")

    try:
        appstream.batch_associate_user_stack(
            UserStackAssociations=[{
                "StackName": stack_name,
                "UserName":  email,
                "AuthenticationType": "USERPOOL"
            }]
        )
        print(f"  {email} → {stack_name}")
    except Exception:
        pass


def provision_users(appstream, cfg):
    """Bulk-add users from config users.app / users.desktop / users.both."""
    p        = cfg["project"]
    users    = cfg.get("users", {})
    app_stack     = f"{p}-stack"
    desktop_stack = f"{p}-stack-desktop"

    app_list     = users.get("app", [])
    desktop_list = users.get("desktop", [])
    both_list    = users.get("both", [])

    tasks = []
    for email in app_list:
        tasks.append((email, app_stack, "APP"))
    for email in desktop_list:
        tasks.append((email, desktop_stack, "DESKTOP"))
    for email in both_list:
        tasks.append((email, app_stack, "APP"))
        tasks.append((email, desktop_stack, "DESKTOP"))

    if not tasks:
        print("  No users configured in config.json users.app / users.desktop / users.both")
        return

    print(f"  Provisioning {len(tasks)} assignment(s) from config...\n")
    for email, stack, label in tasks:
        print(f"  [{label}] {email} → {stack}")
        add_user(appstream, email, stack)


def remove_user(appstream, email):
    email = email.strip().lower()
    try:
        appstream.disable_user(UserName=email, AuthenticationType="USERPOOL")
        print(f"  {email} — disabled")
    except appstream.exceptions.ResourceNotFoundException:
        print(f"  {email} — not found")


def list_users(appstream):
    users = appstream.describe_users(AuthenticationType="USERPOOL").get("Users", [])
    if not users:
        print("  No users in pool")
        return
    print(f"  {'Email':<45} {'Status':<25} {'Last Login'}")
    print(f"  {'-'*45} {'-'*25} {'-'*20}")
    for u in sorted(users, key=lambda x: x["UserName"]):
        last = str(u.get("LastLoginTime", "Never"))[:19]
        print(f"  {u['UserName']:<45} {u.get('Status',''):<25} {last}")

# ── Streaming URLs ─────────────────────────────────────────────────────────────

def get_url(appstream, email, fleet_name, stack_name, validity):
    email = email.strip().lower()
    resp  = appstream.create_streaming_url(
        StackName=stack_name,
        FleetName=fleet_name,
        UserId=email,
        Validity=validity,
    )
    url    = resp["StreamingURL"]
    expiry = resp["Expires"].strftime("%Y-%m-%d %H:%M UTC")
    print(f"\n  User    : {email}")
    print(f"  Fleet   : {fleet_name}")
    print(f"  URL     : {url}")
    print(f"  Expires : {expiry} ({validity // 3600}h)\n")
    return url


def get_urls(appstream, emails, fleet_name, stack_name, validity):
    print(f"\n  Generating URLs for {len(emails)} attendee(s) — {fleet_name}\n")
    for email in emails:
        get_url(appstream, email, fleet_name, stack_name, validity)

# ── Status ─────────────────────────────────────────────────────────────────────

def status(appstream, cfg):
    p = cfg["project"]
    for suffix, label in [("", "APP"), ("-desktop", "DESKTOP")]:
        fleet_name = f"{p}-fleet{suffix}"
        stack_name = f"{p}-stack{suffix}"
        try:
            fleet = appstream.describe_fleets(Names=[fleet_name])["Fleets"][0]
            state = fleet["State"]
            cap   = fleet.get("ComputeCapacity", {})
            print(f"\n  [{label}] Fleet: {fleet_name}")
            print(f"  State    : {state}")
            if state == "RUNNING":
                print(f"  Capacity : desired={cap.get('Desired',0)} running={cap.get('Running',0)} "
                      f"in-use={cap.get('InUse',0)} available={cap.get('Available',0)}")

            sessions = appstream.describe_sessions(FleetName=fleet_name, StackName=stack_name).get("Sessions", [])
            print(f"  Sessions : {len(sessions)}")
            for s in sessions:
                user    = s.get("UserId", "url-user")
                conn    = s.get("ConnectionState", "")
                started = str(s.get("StartTime", ""))[:19]
                print(f"    {user:<40} {conn:<15} {started}")
        except Exception:
            print(f"\n  [{label}] Fleet: {fleet_name} — not found")

# ── Main ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AppStream Training Manager",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  Start APP fleet for 8 attendees:
    python manage_training.py --start --users 8

  Start DESKTOP fleet for 5 attendees:
    python manage_training.py --start --users 5 --desktop

  Generate URLs (APP):
    python manage_training.py --get-urls a@b.com b@c.com

  Generate URLs (DESKTOP):
    python manage_training.py --get-urls a@b.com b@c.com --desktop

  Stop DESKTOP fleet after training:
    python manage_training.py --stop --desktop
"""
    )

    parser.add_argument("--start",       action="store_true",  help="Start fleet")
    parser.add_argument("--stop",        action="store_true",  help="Stop fleet")
    parser.add_argument("--status",      action="store_true",  help="Fleet states + sessions")
    parser.add_argument("--sessions",    action="store_true",  help="Active sessions")
    parser.add_argument("--scale",       type=int, metavar="N")
    parser.add_argument("--users",       type=int, metavar="N", default=1)
    parser.add_argument("--add-user",        metavar="EMAIL")
    parser.add_argument("--add-users",       nargs="+", metavar="EMAIL")
    parser.add_argument("--provision-users", action="store_true", help="Bulk-add users from config.json")
    parser.add_argument("--remove-user",     metavar="EMAIL")
    parser.add_argument("--list-users",      action="store_true")
    parser.add_argument("--get-url",     metavar="EMAIL")
    parser.add_argument("--get-urls",    nargs="+", metavar="EMAIL")
    parser.add_argument("--desktop",     action="store_true",  help="Target DESKTOP fleet/stack instead of APP")
    parser.add_argument("--config",      default="config.json")
    parser.add_argument("--key",    metavar="ACCESS_KEY_ID")
    parser.add_argument("--secret", metavar="SECRET_ACCESS_KEY")
    parser.add_argument("--token",  metavar="SESSION_TOKEN")
    args = parser.parse_args()

    if not any(vars(args).values()):
        parser.print_help()
        sys.exit(0)

    cfg     = load_config(os.path.join(os.path.dirname(__file__), args.config))
    names   = get_names(cfg, desktop=args.desktop)
    mode    = "DESKTOP" if args.desktop else "APP"
    validity = cfg["appstream"]["url_validity_seconds"]

    print(f"AppStream Training Manager — {cfg['project']} [{mode}]")
    print(f"Fleet: {names['fleet']} | Stack: {names['stack']} | Region: {cfg['region']}\n")

    session   = get_session(cfg, args.key, args.secret, args.token)
    appstream = session.client("appstream", region_name=cfg["region"])

    if args.start:
        start_fleet(appstream, names["fleet"], args.users)
    elif args.stop:
        stop_fleet(appstream, names["fleet"], names["stack"])
    elif args.scale:
        scale_fleet(appstream, names["fleet"], args.scale)
    elif args.status or args.sessions:
        status(appstream, cfg)
    elif args.add_user:
        add_user(appstream, args.add_user, names["stack"])
    elif args.add_users:
        for email in args.add_users:
            add_user(appstream, email, names["stack"])
    elif args.provision_users:
        provision_users(appstream, cfg)
    elif args.remove_user:
        remove_user(appstream, args.remove_user)
    elif args.list_users:
        list_users(appstream)
    elif args.get_url:
        get_url(appstream, args.get_url, names["fleet"], names["stack"], validity)
    elif args.get_urls:
        get_urls(appstream, args.get_urls, names["fleet"], names["stack"], validity)
