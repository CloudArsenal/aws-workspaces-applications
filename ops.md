# AppStream — Ops Runbook

**Deploy script:** `python/deploy_appstream.py` — provisions all AWS infrastructure (SGs, VPC endpoints, Image Builder, Fleet, Stack)
**Management script:** `python/manage_training.py` — day-to-day user and URL management
**Config:** `python/config.json` — all parameters (account, VPC, subnets, project name)
**Setup:** `pip install -r python/requirements.txt`

---

## Deployment (Python — Recommended)

```bash
# Phase 1 — Security groups + VPC endpoints + Image Builder
python deploy_appstream.py --phase1

# (Manual step — connect to Image Builder, install apps, create image)

# Phase 2 — Fleet + Stack (APP mode, default)
python deploy_appstream.py --phase2

# Phase 2 — DESKTOP mode (runs in parallel, keeps APP stack intact)
python deploy_appstream.py --phase2 --stream-view DESKTOP

# Check all resource states
python deploy_appstream.py --status

# Teardown everything
python deploy_appstream.py --teardown

# Teardown desktop fleet only
python deploy_appstream.py --teardown --stream-view DESKTOP

# Use alternate config (multi-customer)
python deploy_appstream.py --phase1 --config config-customer2.json
```

---

## APP vs DESKTOP — Which to Use?

| Mode | User sees | When to use | Extra flag |
|---|---|---|---|
| **APP** (default) | Individual app windows, one at a time | Standard training sessions | _(none)_ |
| **DESKTOP** | Full Windows desktop, all apps simultaneously | Power users, multi-app workflows | `--desktop` |

Both fleets can run at the same time. Switching a user = send them a different URL. No re-provisioning.

---

## Getting AWS Credentials

**Option A — SSO profile (recommended)**

```bash
# One-time setup — creates a named profile
aws configure sso
# Follow prompts: SSO URL, account ID, region
# Note the profile name you choose — set it as "profile" in config.json

# Login before each session (tokens expire ~8 hrs)
aws sso login --profile YourProfileName

# Verify
aws sts get-caller-identity --profile YourProfileName
```

> `config.json → profile` must match exactly what you set during `aws configure sso`.

**Option B — Temporary credentials from AWS console**

1. AWS console → top-right account menu → **Security credentials** (or SSO portal → your account → **Command line access**)
2. Copy `Access Key ID`, `Secret Access Key`, `Session Token`
3. Paste inline:
```bash
python manage_training.py --start --users 10 --key ASIA... --secret xxx --token yyy
```
4. Or set env vars once for the session:
```bash
export AWS_ACCESS_KEY_ID=ASIA...
export AWS_SECRET_ACCESS_KEY=xxx
export AWS_SESSION_TOKEN=yyy

python manage_training.py --start --users 10
```

> Temp credentials expire in ~1 hour. Refresh from the console on auth errors.

---

## Before Every Training Session

```bash
cd python

# APP mode (default)
python manage_training.py --start --users 10          # Start fleet, 10 instances
python manage_training.py --get-urls a@b.com b@c.com  # Generate streaming URLs

# DESKTOP mode
python manage_training.py --start --users 10 --desktop
python manage_training.py --get-urls a@b.com b@c.com --desktop
```

> Fleet takes ~5 min to reach RUNNING — start before the session.
> Streaming URLs are valid 8 hours — no need to regenerate mid-session.
> Share URLs via Teams/email — attendees click, Windows opens in browser. No password needed.

---

## During Training

```bash
# Check who is connected (both APP and DESKTOP fleets shown)
python manage_training.py --status

# Scale up on the fly (more attendees joined)
python manage_training.py --scale 15
python manage_training.py --scale 15 --desktop        # Scale DESKTOP fleet

# Scale down (optional)
python manage_training.py --scale 8
```

---

## After Training

```bash
# Stop fleet — zero streaming cost
python manage_training.py --stop
python manage_training.py --stop --desktop            # Stop DESKTOP fleet
```

> Always stop when done. On-Demand fleet does NOT auto-stop — the 5-min idle timeout only
> disconnects individual sessions. Fleet keeps running (and billing) until explicitly stopped.

---

## Streaming URLs vs User Pool — When to Use Which

| | Streaming URL | User Pool account |
|---|---|---|
| **How** | `--get-url email` → share link | `--add-user email` → invite email sent |
| **Password** | None — click and stream | User sets password from invite |
| **Expiry** | 8 hours | Persistent until disabled |
| **Best for** | External attendees, demos, one-off training | Internal trainers, recurring access |

---

## User Pool Management

```bash
# Bulk-add all users from config.json (app / desktop / both lists)
python manage_training.py --provision-users

# Add one user — invite email sent automatically
python manage_training.py --add-user trainer@your-company.com
python manage_training.py --add-user trainer@your-company.com --desktop  # Add to DESKTOP stack

# Add multiple users at once
python manage_training.py --add-users a@your-company.com b@your-company.com c@your-company.com

# List all users and status
python manage_training.py --list-users

# Revoke access (disables account, does not delete)
python manage_training.py --remove-user contractor@your-company.com
```

> To pre-configure users before a session, edit `config.json` `users.app` / `users.desktop` / `users.both`, then run `--provision-users`. Users in `both` are added to both stacks in one shot.

---

## Quick Reference

| Task | APP command | DESKTOP command |
|---|---|---|
| Start fleet (10 users) | `--start --users 10` | `--start --users 10 --desktop` |
| Stop fleet | `--stop` | `--stop --desktop` |
| Scale mid-session | `--scale N` | `--scale N --desktop` |
| Generate URL(s) | `--get-urls email1 email2` | `--get-urls email1 email2 --desktop` |
| Check status + sessions | `--status` | (shows both fleets) |
| Provision users from config | `--provision-users` | (handles all modes) |
| Add user to stack | `--add-user email` | `--add-user email --desktop` |
| List all users | `--list-users` | (shared user pool) |
| Disable user | `--remove-user email` | (shared user pool) |

---

## Cost Reference

| Fleet State | Cost |
|---|---|
| STOPPED | $0 streaming |
| RUNNING — no sessions | ~$0.023/hr per provisioned instance |
| RUNNING — active session | ~$0.60/hr per streaming instance (`stream.standard.large`) |
| VPC Endpoints (always on) | ~$0.01/hr each (~$15/month fixed) |

**Rule: Stop the fleet after every session.** `--stop` takes ~2 min.

---

## Infrastructure Management (IT Only)

Deployment is via Terraform — see `README.md` for full deploy commands.

```bash
cd terraform

# Phase 1 — once per account
terraform apply phase1.tfplan

# Phase 2 — APP fleet
terraform apply -var-file=example.tfvars

# Phase 2 — DESKTOP fleet (parallel, APP untouched)
terraform apply -var-file=example.tfvars -var="stream_view=DESKTOP"

# Teardown
terraform destroy -var-file=example.tfvars
```
