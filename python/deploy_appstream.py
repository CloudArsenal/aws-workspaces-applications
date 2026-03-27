"""
AppStream Deployer — config-driven, replicable across accounts/customers

Reads all parameters from config.json. To deploy for a new customer:
  1. Copy config.json → config-newcustomer.json
  2. Edit account, VPC, subnet, project name
  3. Run with --config config-newcustomer.json

Usage:
    python deploy_appstream.py --phase1                          # SGs + VPC Endpoints + Image Builder (APP mode)
    python deploy_appstream.py --phase2                          # Fleet + Stack (APP mode)
    python deploy_appstream.py --phase2 --stream-view DESKTOP    # Fleet + Stack (DESKTOP mode — parallel, no teardown needed)
    python deploy_appstream.py --status                          # All resource states
    python deploy_appstream.py --teardown                        # Remove all resources
    python deploy_appstream.py --teardown --stream-view DESKTOP  # Remove desktop resources only
    python deploy_appstream.py --phase1 --config other.json      # Use alternate config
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

def resource_names(cfg, stream_view="APP"):
    p = cfg["project"]
    suffix = "-desktop" if stream_view == "DESKTOP" else ""
    return {
        "fleet":        f"{p}-fleet{suffix}",
        "stack":        f"{p}-stack{suffix}",
        "image_builder": f"{p}-image-builder",
        "fleet_sg":     f"{p}-appstream-fleet-sg",
        "endpoint_sg":  f"{p}-appstream-endpoint-sg",
    }

# ── Session ─────────────────────────────────────────────────────────────────────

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

# ── Helpers ─────────────────────────────────────────────────────────────────────

def find_sg(ec2, name, vpc_id):
    resp = ec2.describe_security_groups(
        Filters=[{"Name": "group-name", "Values": [name]},
                 {"Name": "vpc-id",    "Values": [vpc_id]}]
    )
    return resp["SecurityGroups"][0]["GroupId"] if resp["SecurityGroups"] else None

def make_tags(cfg, name):
    tags = [{"Key": k, "Value": v} for k, v in cfg["tags"].items()]
    tags.append({"Key": "Name", "Value": name})
    return tags

# ── Phase 1: SGs + VPC Endpoints + Image Builder ──────────────────────────────

def phase1(session, cfg):
    ec2       = session.client("ec2")
    appstream = session.client("appstream")
    names     = resource_names(cfg)
    net       = cfg["network"]
    vpc_id    = net["vpc_id"]
    subnet    = net["private_subnet"]
    vpc_cidr  = net["vpc_cidr"]
    region    = cfg["region"]

    print("── Phase 1: Security Groups ─────────────────────────────────────")

    # AppStream Fleet SG
    fleet_sg_id = find_sg(ec2, names["fleet_sg"], vpc_id)
    if fleet_sg_id:
        print(f"  Fleet SG already exists: {fleet_sg_id}")
    else:
        sg = ec2.create_security_group(
            GroupName=names["fleet_sg"],
            Description="AppStream fleet — outbound to app servers and VPC endpoints",
            VpcId=vpc_id,
            TagSpecifications=[{"ResourceType": "security-group",
                                 "Tags": make_tags(cfg, names["fleet_sg"])}]
        )
        fleet_sg_id = sg["GroupId"]
        try:
            ec2.revoke_security_group_egress(
                GroupId=fleet_sg_id,
                IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]
            )
        except Exception:
            pass
        ec2.authorize_security_group_egress(
            GroupId=fleet_sg_id,
            IpPermissions=[
                {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                 "IpRanges": [{"CidrIp": vpc_cidr, "Description": "HTTPS to VPC endpoints"}]},
                {"IpProtocol": "tcp", "FromPort": 22,  "ToPort": 22,
                 "IpRanges": [{"CidrIp": vpc_cidr, "Description": "SSH to app servers"}]},
                {"IpProtocol": "tcp", "FromPort": 80,  "ToPort": 80,
                 "IpRanges": [{"CidrIp": vpc_cidr, "Description": "HTTP to app servers"}]},
                {"IpProtocol": "tcp", "FromPort": 8080, "ToPort": 8080,
                 "IpRanges": [{"CidrIp": vpc_cidr, "Description": "App server custom port"}]},
            ]
        )
        print(f"  Fleet SG created: {fleet_sg_id}")

    # Endpoint SG
    endpoint_sg_id = find_sg(ec2, names["endpoint_sg"], vpc_id)
    if endpoint_sg_id:
        print(f"  Endpoint SG already exists: {endpoint_sg_id}")
    else:
        sg = ec2.create_security_group(
            GroupName=names["endpoint_sg"],
            Description="AppStream VPC endpoints — HTTPS from AppStream fleet only",
            VpcId=vpc_id,
            TagSpecifications=[{"ResourceType": "security-group",
                                 "Tags": make_tags(cfg, names["endpoint_sg"])}]
        )
        endpoint_sg_id = sg["GroupId"]
        ec2.authorize_security_group_ingress(
            GroupId=endpoint_sg_id,
            IpPermissions=[{
                "IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                "UserIdGroupPairs": [{"GroupId": fleet_sg_id,
                                      "Description": "HTTPS from AppStream fleet"}]
            }]
        )
        print(f"  Endpoint SG created: {endpoint_sg_id}")

    print("\n── Phase 1: VPC Interface Endpoints ─────────────────────────────")

    existing_eps     = ec2.describe_vpc_endpoints(
        Filters=[{"Name": "vpc-id", "Values": [vpc_id]},
                 {"Name": "vpc-endpoint-state", "Values": ["available", "pending"]}]
    )
    existing_services = [ep["ServiceName"] for ep in existing_eps["VpcEndpoints"]]

    for svc_suffix, label in [
        ("appstream.streaming", "AppStream Streaming"),
        ("appstream2",          "AppStream API"),
    ]:
        svc_name = f"com.amazonaws.{region}.{svc_suffix}"
        if svc_name in existing_services:
            print(f"  {label} endpoint already exists")
        else:
            ec2.create_vpc_endpoint(
                VpcId=vpc_id,
                ServiceName=svc_name,
                VpcEndpointType="Interface",
                SubnetIds=[subnet],
                SecurityGroupIds=[endpoint_sg_id],
                PrivateDnsEnabled=True,
                TagSpecifications=[{"ResourceType": "vpc-endpoint",
                                    "Tags": make_tags(cfg, f"{cfg['project']}-{svc_suffix}-ep")}]
            )
            print(f"  {label} endpoint created")

    print("\n── Phase 1: Image Builder ────────────────────────────────────────")

    try:
        resp  = appstream.describe_image_builders(Names=[names["image_builder"]])
        state = resp["ImageBuilders"][0]["State"]
        print(f"  Image Builder already exists — state: {state}")
    except appstream.exceptions.ResourceNotFoundException:
        appstream.create_image_builder(
            Name=names["image_builder"],
            InstanceType=cfg["appstream"]["instance_type"],
            ImageName=cfg["appstream"]["base_image"],
            EnableDefaultInternetAccess=False,
            VpcConfig={"SubnetIds": [subnet], "SecurityGroupIds": [fleet_sg_id]},
            Tags={**cfg["tags"], "Name": names["image_builder"]}
        )
        print("  Image Builder creating — ~10-15 min to RUNNING")

    image_name = cfg["appstream"]["custom_image"]
    print(f"""
╔══════════════════════════════════════════════════════════════════╗
║  PHASE 1 COMPLETE                                               ║
║                                                                  ║
║  MANUAL STEP before Phase 2:                                    ║
║  1. Wait for Image Builder → RUNNING (~10-15 min)               ║
║  2. Console → WorkSpaces Applications → Image Builders          ║
║  3. Connect → install apps → Image Assistant                    ║
║  4. Name image: {image_name:<48} ║
║  5. Wait → AVAILABLE (~15-20 min)                               ║
║  6. python deploy_appstream.py --phase2                         ║
╚══════════════════════════════════════════════════════════════════╝
""")

# ── Phase 2: Fleet + Stack ─────────────────────────────────────────────────────

def phase2(session, cfg, stream_view="APP"):
    ec2       = session.client("ec2")
    appstream = session.client("appstream")
    names     = resource_names(cfg, stream_view)
    net       = cfg["network"]
    as_cfg    = cfg["appstream"]

    fleet_sg_id = find_sg(ec2, names["fleet_sg"], net["vpc_id"])
    if not fleet_sg_id:
        print("ERROR: Fleet SG not found — run --phase1 first")
        sys.exit(1)

    mode_label = "DESKTOP (full Windows)" if stream_view == "DESKTOP" else "APP (individual apps)"
    print(f"── Phase 2: Fleet [{mode_label}] ──────────────────────────────────")

    try:
        resp  = appstream.describe_fleets(Names=[names["fleet"]])
        state = resp["Fleets"][0]["State"]
        print(f"  Fleet already exists — state: {state}")
    except appstream.exceptions.ResourceNotFoundException:
        kwargs = dict(
            Name=names["fleet"],
            InstanceType=as_cfg["instance_type"],
            FleetType=as_cfg["fleet_type"],
            ImageName=as_cfg["custom_image"],
            ComputeCapacity={"DesiredInstances": 1},
            VpcConfig={"SubnetIds": [net["private_subnet"]], "SecurityGroupIds": [fleet_sg_id]},
            MaxUserDurationInSeconds=as_cfg["max_user_duration"],
            DisconnectTimeoutInSeconds=as_cfg["disconnect_timeout"],
            EnableDefaultInternetAccess=False,
            StreamView=stream_view,
            Tags={**cfg["tags"], "Name": names["fleet"]}
        )
        appstream.create_fleet(**kwargs)
        print(f"  Fleet created ({stream_view} mode) — starting...")
        appstream.start_fleet(Name=names["fleet"])
        _wait_fleet(appstream, names["fleet"], "RUNNING")

    print(f"\n── Phase 2: Stack ────────────────────────────────────────────────")

    try:
        appstream.describe_stacks(Names=[names["stack"]])
        print(f"  Stack already exists: {names['stack']}")
    except appstream.exceptions.ResourceNotFoundException:
        appstream.create_stack(
            Name=names["stack"],
            Description=f"{cfg['project']} Remote Training Lab ({stream_view})",
            UserSettings=[
                {"Action": "CLIPBOARD_COPY_FROM_LOCAL_DEVICE", "Permission": "ENABLED"},
                {"Action": "CLIPBOARD_COPY_TO_LOCAL_DEVICE",   "Permission": "ENABLED"},
                {"Action": "FILE_UPLOAD",                      "Permission": "DISABLED"},
                {"Action": "FILE_DOWNLOAD",                    "Permission": "DISABLED"},
                {"Action": "PRINTING_TO_LOCAL_DEVICE",         "Permission": "DISABLED"},
            ],
            Tags={**cfg["tags"], "Name": names["stack"]}
        )
        print(f"  Stack created: {names['stack']}")

    try:
        appstream.associate_fleet(FleetName=names["fleet"], StackName=names["stack"])
        print(f"  Fleet → Stack associated")
    except appstream.exceptions.ResourceInUseException:
        print(f"  Fleet already associated")

    print(f"\n── Phase 2: Test User ────────────────────────────────────────────")
    _create_user(appstream, cfg["users"]["test_user_email"], names["stack"])

    print(f"""
╔══════════════════════════════════════════════════════════════════╗
║  PHASE 2 COMPLETE — APPSTREAM READY ({stream_view:<6})               ║
║                                                                  ║
║  Fleet : {names['fleet']:<54} ║
║  Stack : {names['stack']:<54} ║
║                                                                  ║
║  Generate URLs:                                                  ║
║    python manage_training.py --get-url user@example.com         ║
║    (add --desktop for desktop fleet URLs)                        ║
╚══════════════════════════════════════════════════════════════════╝
""")

def _wait_fleet(appstream, fleet_name, target_state, retries=40, interval=15):
    for _ in range(retries):
        state = appstream.describe_fleets(Names=[fleet_name])["Fleets"][0]["State"]
        print(f"    Fleet state: {state}")
        if state == target_state:
            return
        time.sleep(interval)
    print(f"  Timed out waiting for {target_state}")
    sys.exit(1)

def _create_user(appstream, email, stack_name):
    users = appstream.describe_users(AuthenticationType="USERPOOL").get("Users", [])
    if not any(u["UserName"] == email for u in users):
        appstream.create_user(
            UserName=email,
            AuthenticationType="USERPOOL",
            FirstName=email.split("@")[0].split(".")[0].capitalize(),
            LastName="User"
        )
    try:
        appstream.batch_associate_user_stack(
            UserStackAssociations=[{
                "StackName": stack_name,
                "UserName":  email,
                "AuthenticationType": "USERPOOL"
            }]
        )
        print(f"  User {email} → {stack_name}")
    except Exception:
        print(f"  User {email} already associated")

# ── Status ─────────────────────────────────────────────────────────────────────

def status(session, cfg):
    ec2       = session.client("ec2")
    appstream = session.client("appstream")
    vpc_id    = cfg["network"]["vpc_id"]
    p         = cfg["project"]

    print("── Resource Status ───────────────────────────────────────────────")

    for name in [f"{p}-appstream-fleet-sg", f"{p}-appstream-endpoint-sg"]:
        sg_id = find_sg(ec2, name, vpc_id)
        print(f"  SG  {name}: {'✓ ' + sg_id if sg_id else '✗ not found'}")

    eps = ec2.describe_vpc_endpoints(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])
    for ep in eps["VpcEndpoints"]:
        if "appstream" in ep["ServiceName"]:
            svc = ep["ServiceName"].split(".")[-1]
            print(f"  EP  {svc}: ✓ {ep['VpcEndpointId']} — {ep['State']}")

    for fleet_name in [f"{p}-fleet", f"{p}-fleet-desktop"]:
        try:
            f     = appstream.describe_fleets(Names=[fleet_name])["Fleets"][0]
            state = f["State"]
            view  = f.get("StreamView", "APP")
            cap   = f.get("ComputeCapacity", {})
            print(f"  FL  {fleet_name}: ✓ {state} | {view} | desired={cap.get('Desired',0)} running={cap.get('Running',0)}")
        except Exception:
            print(f"  FL  {fleet_name}: ✗ not found")

    for stack_name in [f"{p}-stack", f"{p}-stack-desktop"]:
        try:
            appstream.describe_stacks(Names=[stack_name])
            print(f"  ST  {stack_name}: ✓ EXISTS")
        except Exception:
            print(f"  ST  {stack_name}: ✗ not found")

# ── Teardown ───────────────────────────────────────────────────────────────────

def teardown(session, cfg, stream_view=None):
    ec2       = session.client("ec2")
    appstream = session.client("appstream")
    vpc_id    = cfg["network"]["vpc_id"]
    p         = cfg["project"]

    # Determine which fleets/stacks to tear down
    views = [stream_view] if stream_view else ["APP", "DESKTOP"]

    print("── Teardown ──────────────────────────────────────────────────────")

    for view in views:
        names = resource_names(cfg, view)
        for fleet_name, stack_name in [(names["fleet"], names["stack"])]:
            try:
                appstream.stop_fleet(Name=fleet_name)
                print(f"  Stopping {fleet_name}...")
                _wait_fleet(appstream, fleet_name, "STOPPED")
                appstream.delete_fleet(Name=fleet_name)
                print(f"  Fleet deleted: {fleet_name}")
            except Exception as e:
                print(f"  Fleet {fleet_name}: {e}")

            try:
                appstream.delete_stack(Name=stack_name)
                print(f"  Stack deleted: {stack_name}")
            except Exception as e:
                print(f"  Stack {stack_name}: {e}")

    # Only remove shared infra (SGs, endpoints, Image Builder) if full teardown
    if not stream_view:
        try:
            appstream.delete_image_builder(Name=f"{p}-image-builder")
            print(f"  Image Builder deleted")
        except Exception as e:
            print(f"  Image Builder: {e}")

        eps = ec2.describe_vpc_endpoints(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])
        ep_ids = [ep["VpcEndpointId"] for ep in eps["VpcEndpoints"] if "appstream" in ep["ServiceName"]]
        if ep_ids:
            ec2.delete_vpc_endpoints(VpcEndpointIds=ep_ids)
            print(f"  VPC Endpoints deleted: {ep_ids}")

        time.sleep(10)
        for sg_name in [f"{p}-appstream-fleet-sg", f"{p}-appstream-endpoint-sg"]:
            sg_id = find_sg(ec2, sg_name, vpc_id)
            if sg_id:
                try:
                    ec2.delete_security_group(GroupId=sg_id)
                    print(f"  SG deleted: {sg_name}")
                except Exception as e:
                    print(f"  SG {sg_name}: {e}")

    print("  Teardown complete")

# ── Main ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AppStream Deployer — config-driven",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  Deploy APP mode (default):
    python deploy_appstream.py --phase1
    python deploy_appstream.py --phase2

  Deploy DESKTOP mode (parallel — keeps APP stack intact):
    python deploy_appstream.py --phase2 --stream-view DESKTOP

  Different customer config:
    python deploy_appstream.py --phase1 --config config-customer2.json

  Teardown desktop only:
    python deploy_appstream.py --teardown --stream-view DESKTOP
"""
    )
    parser.add_argument("--phase1",      action="store_true", help="Create SGs, VPC endpoints, Image Builder")
    parser.add_argument("--phase2",      action="store_true", help="Create fleet + stack")
    parser.add_argument("--status",      action="store_true", help="Show all resource states")
    parser.add_argument("--teardown",    action="store_true", help="Destroy resources")
    parser.add_argument("--stream-view", choices=["APP", "DESKTOP"], default="APP",
                        help="APP (individual apps) or DESKTOP (full Windows) — default: APP")
    parser.add_argument("--config",      default="config.json", help="Config file path (default: config.json)")
    parser.add_argument("--key",    metavar="ACCESS_KEY_ID")
    parser.add_argument("--secret", metavar="SECRET_ACCESS_KEY")
    parser.add_argument("--token",  metavar="SESSION_TOKEN")
    args = parser.parse_args()

    cfg = load_config(os.path.join(os.path.dirname(__file__), args.config))

    print("AppStream Deployer")
    print(f"Project: {cfg['project']} | Account: {cfg['account_id']} | Region: {cfg['region']}")
    print(f"Config:  {args.config} | Stream View: {args.stream_view}\n")

    session = get_session(cfg, args.key, args.secret, args.token)

    if args.teardown:
        sv = args.stream_view if args.stream_view != "APP" else None
        teardown(session, cfg, sv)
    elif args.status:
        status(session, cfg)
    elif args.phase1:
        phase1(session, cfg)
    elif args.phase2:
        phase2(session, cfg, args.stream_view)
    else:
        parser.print_help()
